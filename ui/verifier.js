/*
 * Browser mirror of src/cairn/verify.py, used by the static UI demo.
 * The Python verifier is the enforcement point; tests/test_ui.py checks that
 * this script returns the same errors on every generated preset when Node is
 * available. No DOM, no external requests, no eval.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.CairnVerifier = factory();
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  var CODE_TOOLS = ["blame", "pickaxe", "recent_changes", "search_code", "show_change"];
  var SHA_RE = /^[0-9a-fA-F]{7,40}$/;

  function escapeRegex(text) {
    return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function preview(text, limit) {
    var cap = limit || 70;
    var oneLine = String(text || "").trim().split(/\s+/).filter(Boolean).join(" ");
    return oneLine.length <= cap ? oneLine : oneLine.slice(0, cap) + "...";
  }

  function refGrounded(ref, outputs) {
    var candidate = String(ref || "").trim();
    if (!candidate) return true;
    var pathPart = candidate.replace(/:\d+$/, "");
    for (var i = 0; i < outputs.length; i += 1) {
      var out = outputs[i];
      if (out.indexOf(candidate) !== -1) return true;
      if (pathPart && pathPart !== candidate && out.indexOf(pathPart) !== -1) return true;
    }
    return false;
  }

  function commitGrounded(commit, text) {
    var prefix = String(commit || "").trim().toLowerCase().slice(0, 7);
    if (!prefix) return false;
    var re = new RegExp("(?:^|[^0-9a-f])" + escapeRegex(prefix), "i");
    return re.test(String(text || ""));
  }

  function hasSymbol(symbol, text) {
    var re = new RegExp(
      "(?:^|[^A-Za-z0-9_])" + escapeRegex(String(symbol || "")) + "(?![A-Za-z0-9_])"
    );
    return re.test(String(text || ""));
  }

  function rootCauseNamesCommit(sha, change) {
    if (!change) return false;
    var cited = String(sha || "").trim().toLowerCase();
    var named = String(change.commit || "").trim().toLowerCase();
    return named.indexOf(cited) === 0 || cited.indexOf(named) === 0;
  }

  function verifyReport(report, toolOutputs, knownMemories) {
    var errors = [];
    var outputsMap = toolOutputs || {};
    var known = knownMemories || [];
    var evidence = Array.isArray(report.evidence) ? report.evidence : [];

    for (var index = 0; index < evidence.length; index += 1) {
      var ev = evidence[index] || {};
      var outputs = outputsMap[ev.source] || [];
      if (!outputs.length) {
        var called = Object.keys(outputsMap).sort().join(", ") || "(none)";
        errors.push(
          "evidence[" + index + "].source '" + ev.source +
          "' was not called successfully; called tools: " + called
        );
        continue;
      }
      var quote = String(ev.quote || "").trim();
      if (quote.length < 4 || !/[0-9A-Za-z]/.test(quote)) {
        errors.push("evidence[" + index + "].quote is too short or has no verifiable content");
        continue;
      }
      if (!outputs.some(function (out) { return String(out).indexOf(quote) !== -1; })) {
        errors.push(
          "evidence[" + index + "].quote is not a verbatim substring of any " +
          ev.source + " result: '" + preview(ev.quote) + "'. Copy an exact snippet " +
          "from the tool output in the conversation."
        );
        continue;
      }
      if (ev.ref && !refGrounded(ev.ref, outputs)) {
        errors.push(
          "evidence[" + index + "].ref '" + ev.ref + "' does not appear in any " +
          ev.source + " result"
        );
      }
    }

    var codeOutputs = [];
    CODE_TOOLS.slice().sort().forEach(function (name) {
      (outputsMap[name] || []).forEach(function (text) {
        codeOutputs.push([name, text]);
      });
    });

    var change = report.causal_change;
    if (change) {
      var commitRaw = String(change.commit || "").trim();
      if (!SHA_RE.test(commitRaw)) {
        errors.push(
          "causal_change.commit must be a 7-40 char hex SHA, got '" + change.commit + "'"
        );
      }
      if (!evidence.some(function (ev) { return CODE_TOOLS.indexOf(ev.source) !== -1; })) {
        errors.push(
          "causal_change requires at least one evidence item whose source is a " +
          "code tool (" + CODE_TOOLS.join(", ") + ")"
        );
      }
      if (!codeOutputs.length) {
        errors.push(
          "causal_change requires a code tool result; call recent_changes, " +
          "show_change, pickaxe, blame or search_code first"
        );
      } else {
        var commit = commitRaw.toLowerCase();
        var needle = commit.slice(0, 7);
        var matching = codeOutputs.filter(function (pair) {
          return commitGrounded(commit, pair[1]) &&
            (!change.path || String(pair[1]).indexOf(change.path) !== -1);
        });
        if (!matching.length) {
          var detail = "commit " + needle;
          if (change.path) detail += " and path '" + change.path + "'";
          errors.push(
            "causal_change: no code tool result contains " + detail + ". " +
            "Use a commit and path actually printed by the code tools."
          );
        } else if (change.symbol) {
          var symbolOk = matching.some(function (pair) {
            return hasSymbol(change.symbol, pair[1]);
          });
          if (!symbolOk) {
            errors.push(
              "causal_change.symbol '" + change.symbol + "' does not appear in the " +
              "code tool output for that commit; omit it or quote a real symbol"
            );
          }
        }
      }
    }

    var rootCause = String(report.root_cause || "");
    var rootRe = /\b(?:commit|sha)\s+`?([0-9a-fA-F]{7,40})`?/gi;
    var match;
    while ((match = rootRe.exec(rootCause)) !== null) {
      if (!rootCauseNamesCommit(match[1], change)) {
        errors.push(
          "root_cause references commit " + match[1] +
          " but causal_change does not name it"
        );
      }
    }
    var fullRe = /(?:^|[^0-9a-fA-F])([0-9a-fA-F]{40})(?![0-9a-fA-F])/g;
    while ((match = fullRe.exec(rootCause)) !== null) {
      if (!rootCauseNamesCommit(match[1], change)) {
        errors.push(
          "root_cause references commit " + match[1] +
          " but causal_change does not name it"
        );
      }
    }

    var past = String(report.past_context || "").trim();
    if (past) {
      if (!known.length) {
        errors.push("past_context is set but no prior incident note was supplied");
      } else if (!known.some(function (name) { return past.indexOf(name) !== -1; })) {
        errors.push(
          "past_context must cite an incident note that was supplied; known: " +
          known.join(", ")
        );
      }
    }

    return errors;
  }

  return { verifyReport: verifyReport };
});
