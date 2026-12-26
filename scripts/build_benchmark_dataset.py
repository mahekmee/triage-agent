"""Generate benchmarks/dataset.json: synthetic, labeled benchmark cases.

Run from the repository root:

    python scripts/build_benchmark_dataset.py

Every case is a synthetic fixture (not a real GitHub Actions run). Each case
has a failure log (or an explicit missing/expired evidence status), a labelled
ground truth with a resolution, an optional planted change and optional
unrelated "distractor" changes in the same commit.
"""

from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "benchmarks" / "dataset.json"
CASES: list[dict] = []


def add(
    case_id: str,
    category: str,
    title: str,
    log: str | None,
    root_cause: str,
    resolution: str,
    terms: list[list[str]],
    *,
    change: tuple[str, str] | None = None,
    distractors: list[tuple[str, str]] | None = None,
    evidence_status: str = "ok",
    incomplete: bool = False,
) -> None:
    case: dict = {
        "id": case_id,
        "category": category,
        "title": title,
        "log": log,
        "evidence_status": evidence_status,
        "incomplete_evidence": incomplete,
        "ground_truth": {
            "failure_category": "unknown" if incomplete else category,
            "root_cause": root_cause,
            "resolution": resolution,
            "root_cause_terms": terms,
        },
    }
    if change is not None:
        case["planted_change"] = {"file_path": change[0], "patch": change[1]}
    if distractors:
        case["distractor_changes"] = [
            {"file_path": path, "patch": patch} for path, patch in distractors
        ]
    CASES.append(case)


README = ("README.md", "@@ -1,2 +1,2 @@\n-Install with pip.\n+Install with pip or uv.")
CHANGELOG = ("CHANGELOG.md", "@@ -1,2 +1,2 @@\n-## Unreleased\n+## 1.4.1")
DOCS = ("docs/setup.md", "@@ -1,2 +1,2 @@\n-See the wiki.\n+See docs/setup.md.")
LINTS = (".github/workflows/lint.yml", "@@ -1,2 +1,2 @@\n-  timeout-minutes: 10\n+  timeout-minutes: 15")

# --------------------------------------------------------------------------- #
# Dependency failures (DEP-01..DEP-10)
# --------------------------------------------------------------------------- #
add(
    "DEP-01",
    "dependency",
    "pip cannot resolve conflicting pins",
    "Collecting app==1.0\n"
    "  Downloading app-1.0-py3-none-any.whl\n"
    "Collecting libfoo==2.0.0\n"
    "Collecting libbar==0.9.0\n"
    "ERROR: Cannot install libbar==0.9.0 and libfoo==2.0.0 because these package "
    "versions have conflicting dependencies.\n"
    "ERROR: ResolutionImpossible\n",
    "requirements.txt pins libfoo==2.0.0 together with libbar==0.9.0, which requires "
    "libfoo<2.0.",
    "Pin libbar to a version compatible with libfoo==2.0.0 or relax the libfoo pin.",
    [["libfoo"], ["libbar"], ["conflict", "pin", "requires", "2.0"]],
    change=(
        "requirements.txt",
        "@@ -1,3 +1,3 @@\n fastapi==0.110.0\n-libfoo==1.9.0\n+libfoo==2.0.0\n libbar==0.9.0",
    ),
    distractors=[README, CHANGELOG],
)
add(
    "DEP-02",
    "dependency",
    "internal package version does not exist on the index",
    "ERROR: Could not find a version that satisfies the requirement "
    "acme-internal-sdk==3.4.1 (from versions: 3.2.0, 3.3.0, 3.4.0)\n"
    "ERROR: No matching distribution found for acme-internal-sdk==3.4.1\n",
    "requirements.txt requests acme-internal-sdk==3.4.1, but the configured package "
    "index only publishes up to 3.4.0.",
    "Publish acme-internal-sdk 3.4.1 to the index or pin the current release 3.4.0.",
    [["acme-internal-sdk"], ["3.4.1"], ["index", "publish", "not found", "unavailable"]],
    change=(
        "requirements.txt",
        "@@ -1,2 +1,2 @@\n-acme-internal-sdk==3.4.0\n+acme-internal-sdk==3.4.1\n fastapi==0.110.0",
    ),
)
add(
    "DEP-03",
    "dependency",
    "npm ERESOLVE peer dependency conflict",
    "npm error code ERESOLVE\n"
    "npm error ERESOLVE unable to resolve dependency tree\n"
    "npm error While resolving: web@4.2.0\n"
    "npm error Found: react@18.2.0\n"
    "npm error Could not resolve dependency:\n"
    "npm error peer react@\"^19.0.0\" from @acme/ui@2.1.0\n",
    "package.json upgrades @acme/ui to 2.1.0, which requires react 19 while the app "
    "stays on react 18.2.0.",
    "Either upgrade react to 19 or pin @acme/ui to the last react-18-compatible release.",
    [["@acme/ui"], ["react"], ["peer", "eresolve", "19", "18"]],
    change=(
        "package.json",
        "@@ -4,3 +4,3 @@\n \"dependencies\": {\n-  \"@acme/ui\": \"1.8.0\",\n+  \"@acme/ui\": \"2.1.0\",",
    ),
    distractors=[DOCS],
)
add(
    "DEP-04",
    "dependency",
    "go module missing from go.sum",
    "go: github.com/acme/kit@v1.3.0: missing go.sum entry for module providing package "
    "github.com/acme/kit/store; to add:\n\tgo mod download github.com/acme/kit\n",
    "go.mod requires github.com/acme/kit v1.3.0 but go.sum has no checksum entry for it "
    "because go mod tidy was not run after the bump.",
    "Run go mod tidy and commit the updated go.sum.",
    [["go.sum"], ["acme/kit", "kit"], ["checksum", "tidy", "missing"]],
    change=(
        "go.mod",
        "@@ -3,3 +3,3 @@\n require (\n-\tgithub.com/acme/kit v1.2.0\n+\tgithub.com/acme/kit v1.3.0",
    ),
)
add(
    "DEP-05",
    "dependency",
    "cargo version solving failed for openssl-sys",
    "error: failed to select a version for the requirement `openssl-sys = \"^0.9.80\"`\n"
    "candidate versions found which didn't match: 0.9.72, 0.9.79\n"
    "required by package `native-tls v0.2.11`\n",
    "Cargo.toml adds a direct openssl-sys ^0.9.80 requirement that native-tls's "
    "resolved dependency graph cannot satisfy.",
    "Align the openssl-sys requirement with the version native-tls resolves or update "
    "native-tls.",
    [["openssl-sys"], ["cargo", "version", "resolve"], ["0.9.80", "native-tls", "conflict"]],
    change=(
        "Cargo.toml",
        "@@ -6,2 +6,3 @@\n native-tls = \"0.2.11\"\n+openssl-sys = \"0.9.80\"",
    ),
)
add(
    "DEP-06",
    "dependency",
    "runtime import fails because pandas was removed",
    "Traceback (most recent call last):\n"
    "  File \"scripts/report.py\", line 4, in <module>\n"
    "    import pandas as pd\n"
    "ModuleNotFoundError: No module named 'pandas'\n",
    "scripts/report.py imports pandas, but pandas was dropped from requirements.txt in "
    "the same change.",
    "Restore pandas in requirements.txt or rewrite report.py to use the csv module.",
    [["pandas"], ["import", "module", "removed", "requirements"]],
    change=(
        "requirements.txt",
        "@@ -2,3 +2,2 @@\n flask==3.0.2\n-pandas==2.2.2\n requests==2.32.0",
    ),
    distractors=[README],
)
add(
    "DEP-07",
    "dependency",
    "npm peer dependency cannot be resolved for @acme/ui",
    "npm error Could not resolve dependency:\n"
    "npm error peer react@\"^18.0.0\" from @acme/ui@3.0.0\n"
    "npm error node_modules/@acme/ui\n"
    "npm error   @acme/ui@\"^3.0.0\" from the root project\n",
    "package.json bumps @acme/ui to 3.0.0, whose peer range react ^18 conflicts with the "
    "installed react version.",
    "Install a react version inside the peer range or use a compatible @acme/ui release.",
    [["@acme/ui"], ["react"], ["peer", "conflict", "range"]],
    change=(
        "package.json",
        "@@ -4,3 +4,3 @@\n \"dependencies\": {\n-  \"@acme/ui\": \"2.4.0\",\n+  \"@acme/ui\": \"3.0.0\",",
    ),
)
add(
    "DEP-08",
    "dependency",
    "cryptography version unavailable for the active Python",
    "ERROR: Could not find a version that satisfies the requirement "
    "cryptography==42.0.0\n"
    "ERROR: No matching distribution found for cryptography==42.0.0\n",
    "requirements.txt pins cryptography==42.0.0, which has no wheel or sdist available "
    "for the job's Python version and index.",
    "Bump the interpreter or pin a cryptography release that supports it.",
    [["cryptography"], ["42.0.0"], ["python", "wheel", "available", "index"]],
    change=(
        "requirements.txt",
        "@@ -1,2 +1,2 @@\n-cryptography==41.0.7\n+cryptography==42.0.0\n requests==2.32.0",
    ),
)
add(
    "DEP-09",
    "dependency",
    "pip reports ResolutionImpossible after adding pydantic v2",
    "Collecting pydantic==2.6.0\n"
    "Collecting fastapi==0.103.0\n"
    "ERROR: Cannot install fastapi==0.103.0 and pydantic==2.6.0 because these package "
    "versions have conflicting dependencies.\n"
    "ERROR: ResolutionImpossible\n",
    "requirements.txt pins pydantic==2.6.0 while fastapi==0.103.0 constrains pydantic "
    "to the 1.x line.",
    "Upgrade fastapi to >=0.110 (pydantic v2 compatible) or keep pydantic on 1.x.",
    [["pydantic"], ["fastapi"], ["conflict", "1.x", "2.", "pin", "resolution"]],
    change=(
        "requirements.txt",
        "@@ -1,3 +1,3 @@\n-fastapi==0.103.0\n+fastapi==0.110.0\n-pydantic==1.10.14\n+pydantic==2.6.0",
    ),
)
add(
    "DEP-10",
    "dependency",
    "PyYAML import fails after dependency cleanup",
    "Traceback (most recent call last):\n"
    "  File \"ci/validate.py\", line 2, in <module>\n"
    "    import yaml\n"
    "ModuleNotFoundError: No module named 'yaml'\n",
    "ci/validate.py imports yaml (PyYAML), but the cleanup change removed PyYAML from "
    "requirements.txt.",
    "Re-add PyYAML to requirements.txt or stop importing yaml in ci/validate.py.",
    [["yaml", "pyyaml"], ["import", "requirements", "removed", "missing"]],
    change=(
        "requirements.txt",
        "@@ -2,3 +2,2 @@\n requests==2.32.0\n-PyYAML==6.0.1\n rich==13.7.1",
    ),
    distractors=[CHANGELOG],
)

# --------------------------------------------------------------------------- #
# Test failures (TEST-01..TEST-10)
# --------------------------------------------------------------------------- #
add(
    "TEST-01",
    "test",
    "expired token accepted by auth middleware",
    "=========================== FAILURES ===========================\n"
    "FAILED tests/test_auth.py::test_expired_token - AssertionError: assert 200 == 401\n"
    "========================= 1 failed, 14 passed in 2.1s =========================\n",
    "tests/test_auth.py::test_expired_token fails because the auth middleware returns "
    "200 for an expired token instead of 401 after the clock-skew exemption change.",
    "Fix the expiry comparison in auth/middleware.py so expired tokens are rejected.",
    [["test_expired_token"], ["expired", "expiry"], ["token"], ["auth", "401"]],
    change=(
        "auth/middleware.py",
        "@@ -18,3 +18,3 @@\n-    if now > claims[\"exp\"]:\n+    if now > claims[\"exp\"] + 60:\n-        raise ExpiredToken\n+        pass",
    ),
    distractors=[README, DOCS],
)
add(
    "TEST-02",
    "test",
    "pytest summary shows three failing parser tests",
    "pytest -q\n"
    "FAILED tests/test_parser.py::test_empty_input - IndexError\n"
    "FAILED tests/test_parser.py::test_quoted_fields - ValueError\n"
    "FAILED tests/test_parser.py::test_trailing_comma - IndexError\n"
    "========================= 3 failed, 20 passed in 1.2s =========================\n",
    "tests/test_parser.py fails on empty input, quoted fields and trailing commas "
    "after tests/test_parser.py was edited without updating the parser.",
    "Update the expected escape handling in tests/test_parser.py and re-run pytest.",
    [["test_parser", "parser"], ["empty", "quoted", "trailing", "escape"],
     ["test", "fail"]],
    change=(
        "tests/test_parser.py",
        "@@ -10,4 +10,4 @@\n def test_empty_input():\n-    assert parse(\"\") == []\n+    assert parse(\"\") is None\n",
    ),
)
add(
    "TEST-03",
    "test",
    "jest suite fails on date formatting",
    "FAIL src/utils/format.test.ts\n"
    "  formatDate\n"
    "    Expected: \"2026-10-17\"\n"
    "    Received: \"17/10/2026\"\n"
    "Test Suites: 1 failed, 3 total\n",
    "src/utils/format.ts switches formatDate to a locale format while the jest test "
    "expects the ISO date string.",
    "Restore ISO formatting in src/utils/format.ts or update the jest expectations.",
    [["formatdate", "format"], ["locale", "date"], ["jest", "test", "iso"]],
    change=(
        "src/utils/format.ts",
        "@@ -4,3 +4,3 @@\n export function formatDate(d: Date) {\n-  return d.toISOString().slice(0, 10);\n+  return d.toLocaleDateString();\n}",
    ),
    distractors=[CHANGELOG],
)
add(
    "TEST-04",
    "test",
    "go test fails in config package",
    "--- FAIL: TestParseConfig (0.00s)\n"
    "    config_test.go:24: expected port 8080, got 0\n"
    "FAIL\tgithub.com/acme/app/config\t0.004s\n",
    "TestParseConfig in config/config_test.go fails because the ParseConfig change "
    "stopped defaulting the port to 8080.",
    "Restore the default port in config/config.go and re-run go test.",
    [["testparseconfig", "parseconfig"], ["port", "8080"], ["config", "default"]],
    change=(
        "config/config.go",
        "@@ -8,3 +8,3 @@\n func ParseConfig() Config {\n-    return Config{Port: 8080}\n+    return Config{}\n}",
    ),
)
add(
    "TEST-05",
    "test",
    "pytest assertion mismatch in calculator",
    "pytest -q tests/test_calc.py\n"
    "================================ FAILURES ================================\n"
    "FAILED tests/test_calc.py::test_add - assert 3 == 4\n"
    "========================= 1 failed, 8 passed in 0.3s =========================\n",
    "tests/test_calc.py::test_add fails because app/calc.py now subtracts instead of "
    "adding in add().",
    "Fix the operator in app/calc.py add() to return a + b.",
    [["calc", "add"], ["sub", "subtract"], ["test", "assert", "3 == 4"]],
    change=(
        "app/calc.py",
        "@@ -1,3 +1,3 @@\n def add(a, b):\n-    return a + b\n+    return a - b",
    ),
    distractors=[DOCS],
)
add(
    "TEST-06",
    "test",
    "maven reports failing unit tests in PaymentServiceTest",
    "[ERROR] Tests run: 12, Failures: 2, Errors: 0, Skipped: 0, Time elapsed: 4.2 s\n"
    "[ERROR] PaymentServiceTest.refundRejectsClosedInvoice: expected <400> but found <200>\n"
    "[ERROR] PaymentServiceTest.refundTwiceIsIdempotent: expected <1> but found <2>\n"
    "There are test failures\n",
    "PaymentServiceTest fails because the refund change in PaymentService no longer "
    "checks the closed-invoice state or idempotency key.",
    "Restore the closed-invoice guard and idempotency check in PaymentService.java.",
    [["paymentservice", "refund"], ["invoice", "idempot", "closed"], ["test", "fail"]],
    change=(
        "src/main/java/PaymentService.java",
        "@@ -22,4 +22,2 @@\n-    if (invoice.isClosed()) throw new BadRequest();\n-    if (seenKey(key)) return prior;\n+    // guard removed",
    ),
)
add(
    "TEST-07",
    "test",
    "pytest cache test fails after TTL change",
    "pytest -q\n"
    "================================ FAILURES ================================\n"
    "FAILED tests/test_cache.py::test_entry_expires - AssertionError: assert True\n"
    "========================= 1 failed, 11 passed in 0.8s =========================\n",
    "tests/test_cache.py::test_entry_expires fails because the cache TTL change in "
    "src/cache.py makes entries live ten times longer.",
    "Restore the TTL unit in src/cache.py from minutes to seconds.",
    [["test_entry_expires", "expire", "ttl"], ["cache"], ["minute", "second", "unit"]],
    change=(
        "src/cache.py",
        "@@ -7,2 +7,2 @@\n-    ttl = seconds\n+    ttl = minutes",
    ),
)
add(
    "TEST-08",
    "test",
    "jest snapshot fails for header component",
    "FAIL src/components/__tests__/Header.test.tsx\n"
    "  Header renders\n"
    "    Snapshot name: `Header renders 1`\n"
    "    Received: \"Sign in\"\n"
    "    Expected: \"Log in\"\n"
    "Test Suites: 1 failed, 1 total\n",
    "src/components/Header.tsx changed the button label from Log in to Sign in "
    "without updating the jest snapshot.",
    "Update the jest snapshot or restore the original label in Header.tsx.",
    [["header"], ["label", "button", "snapshot"], ["sign in", "log in"]],
    change=(
        "src/components/Header.tsx",
        "@@ -12,2 +12,2 @@\n-      Log in\n+      Sign in",
    ),
)
add(
    "TEST-09",
    "test",
    "go test times out in concurrent store test",
    "--- FAIL: TestConcurrentWrite (1.20s)\n"
    "    store_test.go:41: expected 100 rows, got 87\n"
    "FAIL\tgithub.com/acme/app/store\t1.204s\n",
    "TestConcurrentWrite in store/store_test.go fails because the store change removed "
    "the write lock, causing lost updates.",
    "Re-add the mutex around Store.Put in store/store.go.",
    [["testconcurrentwrite", "concurrent"], ["store", "lock", "mutex", "lost update"]],
    change=(
        "store/store.go",
        "@@ -15,4 +15,2 @@\n func (s *Store) Put(k string, v int) {\n-    s.mu.Lock()\n-    defer s.mu.Unlock()\n     s.rows[k] = v",
    ),
    distractors=[README],
)
add(
    "TEST-10",
    "test",
    "pytest billing proration test raises KeyError",
    "pytest -q tests/test_billing.py\n"
    "================================ FAILURES ================================\n"
    "FAILED tests/test_billing.py::test_proration - KeyError: 'plan'\n"
    "========================= 1 failed, 6 passed in 0.5s =========================\n",
    "tests/test_billing.py::test_proration raises KeyError 'plan' because billing.py "
    "renamed the plan field to tier without keeping the old key.",
    "Keep the plan key in billing.py or update test_proration to read tier.",
    [["billing", "proration"], ["keyerror", "plan"], ["rename", "tier", "field"]],
    change=(
        "billing.py",
        "@@ -30,3 +30,3 @@\n-    return {\"plan\": row.plan, \"amount\": row.amount}\n+    return {\"tier\": row.plan, \"amount\": row.amount}",
    ),
)

# --------------------------------------------------------------------------- #
# Type-checking failures (TC-01..TC-10)
# --------------------------------------------------------------------------- #
add(
    "TC-01",
    "type_check",
    "mypy assignment error in views",
    "src/app/views.py:42: error: Incompatible types in assignment (expression has type "
    "\"str\", variable has type \"int\")  [assignment]\n"
    "Found 3 errors in 2 files (checked 12 source files)\n",
    "src/app/views.py assigns a str to the int variable count after the formatting "
    "change.",
    "Pass an int (or convert with int()) in views.py so the assignment matches the "
    "declared type.",
    [["views.py", "views"], ["str", "int", "incompatible"], ["assignment", "type"]],
    change=(
        "src/app/views.py",
        "@@ -40,3 +40,3 @@\n-    count = len(items)\n+    count = str(len(items))",
    ),
    distractors=[README, DOCS],
)
add(
    "TC-02",
    "type_check",
    "tsc reports type mismatch in user store",
    "tsc --noEmit\n"
    "src/store/user.ts:17:5 - error TS2322: Type 'string' is not assignable to type "
    "'number'.\n",
    "src/store/user.ts initializes UserState.id with a string literal in a field "
    "typed as number.",
    "Change the id initializer in user.ts to a number or widen the type.",
    [["user.ts", "user"], ["ts2322", "string", "number"], ["assignable", "type"]],
    change=(
        "src/store/user.ts",
        "@@ -15,3 +15,3 @@\n-  id: number = 0;\n+  id: number = \"0\";",
    ),
)
add(
    "TC-03",
    "type_check",
    "mypy return-value error in parse",
    "src/core/parse.py:88: error: Incompatible return value type (got \"None\", expected "
    "\"dict[str, str]\")  [return-value]\n"
    "Found 1 error in 1 file (checked 9 source files)\n",
    "src/core/parse.py returns None on the empty-input branch of a function annotated "
    "to return dict[str, str].",
    "Return {} instead of None on the empty branch in parse.py.",
    [["parse.py", "parse"], ["none", "dict"], ["return", "return-value"]],
    change=(
        "src/core/parse.py",
        "@@ -84,4 +84,4 @@\n def parse(text: str) -> dict[str, str]:\n     if not text:\n-        return {}\n+        return None",
    ),
)
add(
    "TC-04",
    "type_check",
    "mypy arg-type error in API client",
    "src/api/client.py:31: error: Argument 1 to \"fetch\" has incompatible type "
    "\"str | None\"; expected \"str\"  [arg-type]\n"
    "Found 2 errors in 1 file (checked 8 source files)\n",
    "src/api/client.py passes a possibly-None url to fetch(), which requires str.",
    "Guard the None case or narrow the url type before calling fetch in client.py.",
    [["client.py", "client"], ["none", "str"], ["argument", "arg-type", "fetch"]],
    change=(
        "src/api/client.py",
        "@@ -27,3 +27,3 @@\n-    body = fetch(base_url)\n+    body = fetch(os.environ.get(\"API_URL\"))",
    ),
)
add(
    "TC-05",
    "type_check",
    "tsc strict-null error in useUser hook",
    "tsc --noEmit\n"
    "src/hooks/useUser.ts:23:11 - error TS18047: 'user' is possibly 'null'.\n",
    "src/hooks/useUser.ts reads user.email without narrowing the nullable user value "
    "under strictNullChecks.",
    "Add an early return or optional chaining for the null user in useUser.ts.",
    [["useuser.ts", "useuser"], ["user", "null"], ["ts18047", "possibly", "narrow"]],
    change=(
        "src/hooks/useUser.ts",
        "@@ -20,3 +20,3 @@\n-  return currentUser.email;\n+  return user.email;",
    ),
    distractors=[CHANGELOG],
)
add(
    "TC-06",
    "type_check",
    "mypy name-defined error for missing constant",
    "src/settings.py:9: error: Name \"DATABASE_URL\" is not defined  [name-defined]\n"
    "Found 1 error in 1 file (checked 5 source files)\n",
    "src/settings.py references DATABASE_URL after the constant was renamed to DB_URL.",
    "Reference DB_URL in settings.py or restore the DATABASE_URL alias.",
    [["settings.py", "settings"], ["database_url", "db_url"], ["not defined", "name"]],
    change=(
        "src/settings.py",
        "@@ -5,3 +5,3 @@\n-DB_URL = os.environ[\"DATABASE_URL\"]\n+DB_URL = os.environ[\"DB_URL\"]\n+DATABASE_URL = None",
    ),
)
add(
    "TC-07",
    "type_check",
    "mypy assignment error in job runner",
    "src/jobs/runner.py:57: error: Incompatible types in assignment (expression has type "
    "\"float\", variable has type \"int\")  [assignment]\n"
    "Found 1 error in 1 file (checked 14 source files)\n",
    "src/jobs/runner.py now assigns a float delay to the int retry_delay variable.",
    "Use an int for retry_delay or annotate it as float in runner.py.",
    [["runner.py", "runner"], ["float", "int"], ["delay", "assignment"]],
    change=(
        "src/jobs/runner.py",
        "@@ -55,3 +55,3 @@\n-    retry_delay = 5\n+    retry_delay = 5.5",
    ),
)
add(
    "TC-08",
    "type_check",
    "tsc reports wrong argument count",
    "tsc --noEmit\n"
    "src/api/routes.ts:44:12 - error TS2554: Expected 2 arguments, but got 1.\n",
    "src/api/routes.ts calls createHandler with only the route while the helper now "
    "requires a second auth argument.",
    "Pass the auth middleware as the second argument in routes.ts.",
    [["routes.ts", "routes"], ["argument", "ts2554", "2 arguments"], ["auth", "createhandler"]],
    change=(
        "src/api/routes.ts",
        "@@ -42,3 +42,3 @@\n-  app.get(\"/items\", createHandler(listItems, auth));\n+  app.get(\"/items\", createHandler(listItems));",
    ),
)
add(
    "TC-09",
    "type_check",
    "mypy call-arg error in CLI",
    "src/cli/main.py:18: error: Missing positional argument \"repo\" in call to "
    "\"investigate\"  [call-arg]\n"
    "Found 2 errors in 2 files (checked 11 source files)\n",
    "src/cli/main.py calls investigate without its required repo argument after the "
    "signature change.",
    "Pass repo to investigate() in main.py.",
    [["main.py", "cli"], ["repo", "argument"], ["investigate", "call-arg", "missing"]],
    change=(
        "src/cli/main.py",
        "@@ -16,3 +16,3 @@\n-        result = investigate(repo, args.failure)\n+        result = investigate(args.failure)",
    ),
    distractors=[README],
)
add(
    "TC-10",
    "type_check",
    "mypy attr-defined error on legacy module",
    "src/compat/hooks.py:6: error: Module \"legacy\" has no attribute \"Client\"  "
    "[attr-defined]\n"
    "Found 1 error in 1 file (checked 7 source files)\n",
    "src/compat/hooks.py uses legacy.Client, which no longer exists in the vendored "
    "legacy stub.",
    "Import the renamed LegacyClient from legacy in hooks.py.",
    [["hooks.py", "legacy"], ["client", "attr-defined"], ["attribute", "rename"]],
    change=(
        "src/compat/hooks.py",
        "@@ -4,2 +4,2 @@\n-from legacy import LegacyClient as Client\n+from legacy import Client",
    ),
)

# --------------------------------------------------------------------------- #
# Build failures (BUILD-01..BUILD-10)
# --------------------------------------------------------------------------- #
add(
    "BUILD-01",
    "build",
    "rust mismatched types in lib.rs",
    "error[E0308]: mismatched types\n"
    " --> src/lib.rs:14:5\n"
    "  |\n"
    "14 |     total\n"
    "  |     ^^^^^ expected `u64`, found `usize`\n"
    "error: could not compile `acme` (lib) due to 2 previous errors\n",
    "src/lib.rs returns a usize total from a function whose return type is u64, so "
    "cargo cannot compile the crate.",
    "Cast the total with `as u64` or change the return type in lib.rs.",
    [["lib.rs", "acme"], ["u64", "usize", "mismatch"], ["compile", "e0308", "type"]],
    change=(
        "src/lib.rs",
        "@@ -12,3 +12,3 @@\n fn total_len(xs: &[u8]) -> u64 {\n-    xs.len() as u64\n+    xs.len()",
    ),
    distractors=[CHANGELOG],
)
add(
    "BUILD-02",
    "build",
    "gradle Java compilation failed",
    "> Task :app:compileJava FAILED\n"
    "Compilation failed; see the compiler error output for details.\n"
    "Execution failed for task ':app:compileJava'.\n"
    "BUILD FAILED in 12s\n",
    "The :app:compileJava Gradle task fails after a change in app/src/main/java "
    "introduced a missing return statement.",
    "Fix the compile error in app/src/main/java and re-run the Gradle build.",
    [["compilejava", "gradle", "java"], ["compil"], ["app"]],
    change=(
        "app/src/main/java/App.java",
        "@@ -10,4 +10,3 @@\n public int answer() {\n-    return 42;\n+    // return removed\n }",
    ),
    distractors=[README, LINTS],
)
add(
    "BUILD-03",
    "build",
    "webpack cannot resolve ./missing",
    "ERROR in ./src/index.js 4:0-24\n"
    "Module not found: Error: Can't resolve './missing' in '/app/src'\n"
    "Module build failed (from ./node_modules/babel-loader/lib/index.js)\n",
    "src/index.js imports ./missing, a module that was deleted in the same change, so "
    "webpack's build fails to resolve it.",
    "Restore the module or fix the import path in src/index.js.",
    [["index.js", "missing"], ["webpack", "resolve", "module"], ["import", "babel", "build"]],
    change=(
        "src/index.js",
        "@@ -2,3 +2,3 @@\n-import { boot } from './bootstrap';\n+import { boot } from './missing';",
    ),
)
add(
    "BUILD-04",
    "build",
    "cmake cannot find OpenSSL",
    "CMake Error at CMakeLists.txt:12 (find_package):\n"
    "  Could not find a package configuration file provided by \"OpenSSL\" with any of "
    "the following names: OpenSSLConfig.cmake\n"
    "make: *** [Makefile:101: all] Error 1\n",
    "CMakeLists.txt raises the OpenSSL requirement to 3.2, which is not installed on "
    "the build image, so CMake configuration fails.",
    "Install OpenSSL 3.2 in the build image or lower the find_package version in "
    "CMakeLists.txt.",
    [["openssl"], ["cmake", "cmakelists", "find_package"], ["version", "3.2", "missing"]],
    change=(
        "CMakeLists.txt",
        "@@ -9,2 +9,2 @@\n-find_package(OpenSSL 1.1 REQUIRED)\n+find_package(OpenSSL 3.2 REQUIRED)",
    ),
)
add(
    "BUILD-05",
    "build",
    "rust borrow-checker error in store.rs",
    "error[E0502]: cannot borrow `items` as mutable because it is also borrowed as "
    "immutable\n"
    " --> src/store.rs:27:9\n"
    "error: could not compile `acme` (lib) due to 1 previous error\n",
    "src/store.rs holds an immutable borrow of items while pushing to it, which the "
    "borrow checker rejects.",
    "Collect the value before mutating items in store.rs or clone the borrowed slice.",
    [["store.rs", "items"], ["borrow", "mutable", "e0502"], ["compile", "rust"]],
    change=(
        "src/store.rs",
        "@@ -24,4 +24,4 @@\n-    let n = items.len();\n+    let first = &items[0];\n     items.push(0);\n+    use_value(first);",
    ),
    distractors=[DOCS],
)
add(
    "BUILD-06",
    "build",
    "msbuild cannot find the project file",
    "MSBUILD : error MSB1009: Project file does not exist.\n"
    "Switch: src/Api/Api.csproj\n"
    "The command \"dotnet build src/Api/Api.csproj\" exited with code 1.\n",
    "The workflow builds src/Api/Api.csproj after the project was moved to "
    "src/Api/Api.Server.csproj.",
    "Point the build at the renamed project file or restore the old path.",
    [["api.csproj", "project file"], ["msb1009", "msbuild", "path"], ["renamed", "moved", "missing"]],
    change=(
        ".github/workflows/ci.yml",
        "@@ -18,2 +18,2 @@\n-        run: dotnet build src/Api/Api.Server.csproj\n+        run: dotnet build src/Api/Api.csproj",
    ),
)
add(
    "BUILD-07",
    "build",
    "gradle kotlin compilation failed",
    "> Task :server:compileKotlin FAILED\n"
    "Compilation failed; see the compiler error output for details.\n"
    "Execution failed for task ':server:compileKotlin'.\n"
    "BUILD FAILED in 9s\n",
    "The :server:compileKotlin task fails because a nullable repository result is "
    "passed to a non-null Kotlin constructor parameter.",
    "Handle the null case before constructing the response in the Kotlin server code.",
    [["compilekotlin", "kotlin", "gradle"], ["null", "nullable"], ["server", "compile"]],
    change=(
        "server/src/main/kotlin/Handler.kt",
        "@@ -14,2 +14,2 @@\n-    val row = repo.find(id) ?: return notFound()\n+    val row = repo.find(id)",
    ),
)
add(
    "BUILD-08",
    "build",
    "cmake fails on missing subdirectory",
    "CMake Error at src/CMakeLists.txt:8 (add_subdirectory):\n"
    "  The source directory /app/src/metrics does not contain a CMakeLists.txt file.\n"
    "make: *** [Makefile:45: all] Error 2\n",
    "src/CMakeLists.txt adds src/metrics as a subdirectory, but that directory was "
    "removed in the cleanup change.",
    "Remove the add_subdirectory line or restore src/metrics/CMakeLists.txt.",
    [["cmake", "add_subdirectory", "metrics"], ["directory", "missing", "cmakelists"]],
    change=(
        "src/CMakeLists.txt",
        "@@ -6,2 +6,3 @@\n add_subdirectory(core)\n+add_subdirectory(metrics)",
    ),
    distractors=[README],
)
add(
    "BUILD-09",
    "build",
    "iOS linker fails with undefined symbols",
    "Undefined symbols for architecture arm64:\n"
    "  \"_OBJC_CLASS_$_NotificationBridge\", referenced from:\n"
    "      AppDelegate.o\n"
    "ld: symbol(s) not found for architecture arm64\n"
    "clang: error: linker command failed with exit code 1\n"
    "make: *** [Makefile:33: app] Error 1\n",
    "ios/App/Notification.m is no longer compiled into the target, so "
    "NotificationBridge is missing at link time.",
    "Re-add Notification.m to the Xcode target sources or remove the reference.",
    [["notificationbridge", "notification"], ["linker", "symbol", "undefined"], ["ios", "arm64", "target"]],
    change=(
        "ios/App/Notification.m",
        "@@ -1,2 +1,2 @@\n-#import \"NotificationBridge.h\"\n+#import \"OldBridge.h\"",
    ),
)
add(
    "BUILD-10",
    "build",
    "maven compile phase fails on missing symbol",
    "[INFO] BUILD FAILURE\n"
    "[ERROR] Failed to execute goal org.apache.maven.plugins:maven-compiler-plugin:"
    "3.11.0:compile (default-compile) on project api: Compilation failure\n"
    "[ERROR] /src/main/java/Main.java:[12,5] cannot find symbol\n",
    "Maven's compile phase fails because Main.java references the removed helper "
    "class Formatter.",
    "Restore the Formatter import or update Main.java to the new helper name.",
    [["maven", "build failure", "compile"], ["main.java", "symbol"], ["formatter", "import", "missing"]],
    change=(
        "src/main/java/Main.java",
        "@@ -8,3 +8,2 @@\n-import com.acme.Formatter;\n+import com.acme.OldFormatter;",
    ),
    distractors=[CHANGELOG],
)

# --------------------------------------------------------------------------- #
# Docker / environment failures (DOCK-01..DOCK-10)
# --------------------------------------------------------------------------- #
add(
    "DOCK-01",
    "docker_environment",
    "docker build runs out of disk space",
    "docker build -t acme/app:ci .\n"
    "Step 8/12 : RUN pip install -r requirements.txt\n"
    "ERROR: failed to write /var/lib/docker/tmp/buildkit-mount: no space left on device\n",
    "The Docker build layer fills the runner's /var/lib/docker volume while installing "
    "Python dependencies, so buildkit fails with ENOSPC.",
    "Free runner disk space or add a cleanup step before docker build, and prune old "
    "images.",
    [["disk", "space", "enospc"], ["docker", "buildkit"], ["dependencies", "pip", "layer"]],
    change=(
        "Dockerfile",
        "@@ -5,3 +5,3 @@\n-FROM python:3.12-slim AS base\n+FROM python:3.12 AS base\n-RUN pip install --no-cache-dir -r requirements.txt\n+RUN pip install -r requirements.txt",
    ),
    distractors=[README, LINTS],
)
add(
    "DOCK-02",
    "docker_environment",
    "disk quota exceeded while writing build cache",
    "docker run --rm -v /build:/build acme/builder:2\n"
    "write /build/cache/object.bin: disk quota exceeded\n",
    "The container build cache directory sits on a volume with a small project quota, "
    "so the build fails with disk quota exceeded.",
    "Raise the volume quota or move the build cache to a larger scratch directory.",
    [["quota", "disk"], ["volume", "cache", "build"], ["exceeded", "limit"]],
    change=(
        ".dockerignore",
        "@@ -2,2 +2,2 @@\n-.git\n+.git\n+**/*.bin",
    ),
)
add(
    "DOCK-03",
    "docker_environment",
    "docker daemon unreachable inside the job",
    "docker compose up -d db\n"
    "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker "
    "daemon running?\n",
    "The job runs docker compose on a runner where the Docker daemon is not started, so "
    "the client cannot reach /var/run/docker.sock.",
    "Use a runner with Docker available or start the Docker daemon before docker "
    "compose.",
    [["docker daemon", "dockerd", "daemon"], ["socket", "unix", "connect"], ["unavailable", "not running"]],
    change=(
        "docker-compose.yml",
        "@@ -3,3 +3,3 @@\n services:\n   db:\n-    image: postgres:16\n+    image: postgres:16-alpine",
    ),
)
add(
    "DOCK-04",
    "docker_environment",
    "container killed by OOM",
    "docker run --memory=512m acme/api:ci\n"
    "Status: OOMKilled\n"
    "Exit Code: 137\n"
    "container terminated: out of memory\n",
    "The api container exceeds its 512m memory limit during tests and the kernel OOM "
    "kills it with exit code 137.",
    "Raise the container memory limit or reduce the test worker heap usage.",
    [["oom", "out of memory", "memory", "oomkilled"], ["container", "512m", "137", "limit"]],
    change=(
        "docker-compose.test.yml",
        "@@ -5,2 +5,2 @@\n-      memory: 1g\n+      memory: 512m",
    ),
    distractors=[DOCS],
)
add(
    "DOCK-05",
    "docker_environment",
    "docker buildkit fails on the pnpm build step",
    "#7 [build 4/6] RUN pnpm build\n"
    "#7 ERROR: process \"/bin/sh -c pnpm build\" did not complete successfully: exit "
    "code: 1\n"
    "ERROR: failed to solve: process \"/bin/sh -c pnpm build\" did not complete "
    "successfully: exit code: 1\n",
    "The Docker build's pnpm build stage fails because the Dockerfile copies only "
    "package.json and omits pnpm-lock.yaml, so the install step breaks the build.",
    "Copy pnpm-lock.yaml in the install stage and use pnpm install --frozen-lockfile in "
    "the Dockerfile.",
    [["dockerfile", "docker", "pnpm"], ["lock", "pnpm-lock", "install"], ["build", "copy"]],
    change=(
        "Dockerfile",
        "@@ -6,3 +6,2 @@\n COPY package.json .\n-COPY pnpm-lock.yaml .\n RUN pnpm install --frozen-lockfile",
    ),
)
add(
    "DOCK-06",
    "docker_environment",
    "image tag no longer exists in registry",
    "docker pull ghcr.io/acme/worker:2.4.1\n"
    "Error response from daemon: manifest unknown\n"
    "ERROR: error pulling image configuration: download failed\n",
    "The deploy job pulls ghcr.io/acme/worker:2.4.1, but that tag was never pushed to "
    "the registry (manifest unknown).",
    "Push the worker image tag from the build job or reference an existing tag.",
    [["worker", "manifest unknown", "image"], ["tag", "2.4.1", "registry", "pull"]],
    change=(
        "deploy/docker-compose.yml",
        "@@ -4,2 +4,2 @@\n-    image: ghcr.io/acme/worker:2.4.0\n+    image: ghcr.io/acme/worker:2.4.1",
    ),
)
add(
    "DOCK-07",
    "docker_environment",
    "exec format error running the image",
    "docker run --rm acme/app:1.4\n"
    "standard_init_linux.go:228: exec user process caused: exec format error\n",
    "The image was built for the wrong CPU architecture (arm64 on an amd64 runner), so "
    "docker run fails with exec format error.",
    "Build the image with --platform=linux/amd64 (or run on a matching runner).",
    [["exec format error", "architecture", "platform"], ["arm64", "amd64", "image"], ["docker", "build"]],
    change=(
        "Dockerfile",
        "@@ -1,3 +1,3 @@\n-FROM --platform=linux/amd64 python:3.12-slim\n+FROM --platform=linux/arm64 python:3.12-slim",
    ),
    distractors=[README],
)
add(
    "DOCK-08",
    "docker_environment",
    "ENOSPC while writing test data in the job",
    "OSError: [Errno 28] No space left on device: '/data/artifacts'\n"
    "ERROR: ENOSPC\n",
    "The job writes large test artifacts under /data/artifacts on a runner volume with "
    "too little free space, failing with ENOSPC.",
    "Reduce artifact size or move /data/artifacts to a volume with sufficient capacity.",
    [["enospc", "no space", "disk space"], ["data/artifacts", "artifact", "volume"], ["runner", "storage", "full"]],
    change=(
        "ci/cleanup.sh",
        "@@ -1,3 +1,2 @@\n-docker system prune -af\n-rm -rf /data/artifacts/*\n+rm -rf /tmp/cache",
    ),
)
add(
    "DOCK-09",
    "docker_environment",
    "docker pull hits the registry rate limit",
    "docker pull node:20\n"
    "ERROR: toomanyrequests: You have reached your pull rate limit.\n",
    "The job pulls node:20 anonymously from Docker Hub on a shared runner IP and hits "
    "the registry pull rate limit (toomanyrequests).",
    "Authenticate docker pull with registry credentials or mirror the base image "
    "internally.",
    [["rate limit", "toomanyrequests", "pull"], ["docker hub", "registry", "anonymous"], ["node", "image"]],
    change=(
        ".github/workflows/docker.yml",
        "@@ -12,2 +12,1 @@\n-      - run: docker login ghcr.io -u ${{ github.actor }} -p ${{ secrets.GITHUB_TOKEN }}\n       - run: docker pull node:20",
    ),
)
add(
    "DOCK-10",
    "docker_environment",
    "docker build fails installing system packages",
    "#5 [builder 3/5] RUN apt-get install -y libpq-dev\n"
    "#5 ERROR: process \"/bin/sh -c apt-get install -y libpq-dev\" did not complete "
    "successfully: exit code: 100\n"
    "ERROR: failed to build: failed to solve: executor failed running [/bin/sh -c "
    "apt-get install -y libpq-dev]\n",
    "The Dockerfile runs apt-get install without a preceding apt-get update, so the "
    "image has no package lists and building the builder stage fails.",
    "Add apt-get update before apt-get install in the Dockerfile.",
    [["apt-get", "apt"], ["update", "package list", "libpq"], ["dockerfile", "build", "install"]],
    change=(
        "Dockerfile",
        "@@ -4,3 +4,2 @@\n-RUN apt-get update \\\n-    && apt-get install -y libpq-dev\n+RUN apt-get install -y libpq-dev",
    ),
)

# --------------------------------------------------------------------------- #
# Deployment / configuration failures (DEPCFG-01..DEPCFG-10)
# --------------------------------------------------------------------------- #
add(
    "DEPCFG-01",
    "deployment_config",
    "api pod crash-loops after config change",
    "kubectl get pods -n prod\n"
    "NAME                  READY   STATUS             RESTARTS   AGE\n"
    "api-7d9f8c6b5-4kx2p   0/1     CrashLoopBackOff   8          6m\n"
    "Warning  BackOff  kubelet  Back-off restarting failed container api\n",
    "The api pod crash-loops because the deployment config change points the health "
    "check at /healthz while the app serves /health.",
    "Fix the liveness probe path in deploy/api/deployment.yaml to /health.",
    [["crashloopbackoff", "crash", "crashloop"], ["api", "pod"], ["probe", "health", "healthz"]],
    change=(
        "deploy/api/deployment.yaml",
        "@@ -21,2 +21,2 @@\n-          path: /health\n+          path: /healthz",
    ),
    distractors=[README, DOCS],
)
add(
    "DEPCFG-02",
    "deployment_config",
    "web pod ImagePullBackOff for missing tag",
    "kubectl describe pod web-5c8d9f7b6-9x2lm -n prod\n"
    "Warning  Failed  kubelet  Failed to pull image \"ghcr.io/acme/web:1.9.0\": not found\n"
    "Status: ImagePullBackOff\n",
    "The web deployment references ghcr.io/acme/web:1.9.0, a tag that was never "
    "published, so kubelet reports ImagePullBackOff.",
    "Update the image tag in deploy/web/deployment.yaml to a published version.",
    [["imagepullbackoff", "image"], ["web", "1.9.0", "tag"], ["pull", "registry", "not found"]],
    change=(
        "deploy/web/deployment.yaml",
        "@@ -14,2 +14,2 @@\n-        image: ghcr.io/acme/web:1.8.2\n+        image: ghcr.io/acme/web:1.9.0",
    ),
)
add(
    "DEPCFG-03",
    "deployment_config",
    "helm release upgrade times out",
    "helm upgrade --install checkout ./charts/checkout --wait\n"
    "Error: release checkout failed: timed out waiting for the condition\n",
    "The helm upgrade of checkout times out because the values change raises "
    "readinessProbe.initialDelaySeconds past the helm --wait timeout.",
    "Lower initialDelaySeconds in charts/checkout/values.yaml or raise the helm wait "
    "timeout.",
    [["helm", "release", "upgrade"], ["readiness", "probe", "delay", "timeout"], ["checkout", "wait"]],
    change=(
        "charts/checkout/values.yaml",
        "@@ -18,2 +18,2 @@\n-  initialDelaySeconds: 5\n+  initialDelaySeconds: 600",
    ),
    distractors=[CHANGELOG],
)
add(
    "DEPCFG-04",
    "deployment_config",
    "deployment missing required secret",
    "Error: Missing required secret DATABASE_URL for deployment api\n"
    "Error: failed to deploy api to production\n",
    "The production api deployment references DATABASE_URL, but the new deploy "
    "manifest reads it from a secret that does not exist in the production namespace.",
    "Create the missing secret or fix the secretKeyRef name in the deployment manifest.",
    [["database_url", "secret"], ["missing", "required"], ["api", "production", "deploy"]],
    change=(
        "deploy/api/configmap.yaml",
        "@@ -5,2 +5,2 @@\n-  DATABASE_URL: postgres://api@db:5432/api\n+  DATABASE_URL: ${DATABASE_URL}",
    ),
)
add(
    "DEPCFG-05",
    "deployment_config",
    "billing worker fails without webhook secret",
    "RuntimeError: environment variable STRIPE_WEBHOOK_SECRET is not set\n"
    "ERROR: worker process exited during startup\n",
    "The new billing worker deployment omits STRIPE_WEBHOOK_SECRET from its env block, "
    "so the process exits at startup.",
    "Add STRIPE_WEBHOOK_SECRET to the billing worker env (from a Kubernetes secret).",
    [["stripe_webhook_secret", "webhook", "secret"], ["environment variable", "env", "not set"], ["billing", "worker"]],
    change=(
        "deploy/billing/deployment.yaml",
        "@@ -19,3 +19,2 @@\n         env:\n-          - name: STRIPE_WEBHOOK_SECRET\n-            valueFrom: {secretKeyRef: {name: billing, key: stripe-webhook}}\n+          - name: STRIPE_KEY",
    ),
)
add(
    "DEPCFG-06",
    "deployment_config",
    "terraform apply fails on security group reference",
    "terraform apply -auto-approve\n"
    "Error: failed to terraform apply: resource aws_security_group.web: "
    "InvalidGroup.NotFound: The security group 'sg-0bad' does not exist\n",
    "The terraform change sets the web security group id to a literal sg-0bad instead "
    "of referencing aws_security_group.web.id.",
    "Use the resource reference aws_security_group.web.id in infra/security.tf.",
    [["terraform", "security group", "aws_security_group"], ["sg-0bad", "reference", "literal", "does not exist"]],
    change=(
        "infra/security.tf",
        "@@ -22,2 +22,2 @@\n-  vpc_security_group_ids = [aws_security_group.web.id]\n+  vpc_security_group_ids = [\"sg-0bad\"]",
    ),
    distractors=[README, LINTS],
)
add(
    "DEPCFG-07",
    "deployment_config",
    "kubectl rollout fails its progress deadline",
    "kubectl rollout status deployment/api -n prod\n"
    "Waiting for deployment \"api\" rollout to finish: 0 of 3 updated replicas are available...\n"
    "error: rollout failed: deployment \"api\" exceeded its progress deadline\n",
    "The api rollout fails because the new deployment requests 2Gi of memory per pod, "
    "which the cluster nodes cannot schedule.",
    "Lower the memory request in deploy/api/deployment.yaml or add a larger node pool.",
    [["rollout", "deployment", "api"], ["memory", "request", "2gi", "schedule"], ["deadline", "replicas"]],
    change=(
        "deploy/api/deployment.yaml",
        "@@ -31,2 +31,2 @@\n-            memory: 512Mi\n+            memory: 2Gi",
    ),
)
add(
    "DEPCFG-08",
    "deployment_config",
    "invalid replica value rejected by the API server",
    "kubectl apply -f deploy/api/\n"
    "The Deployment \"api\" is invalid: spec.replicas: Invalid value: \"many\": must be "
    "an integer\n",
    "deploy/api/deployment.yaml sets spec.replicas to the string \"many\" instead of an "
    "integer.",
    "Set spec.replicas to a valid integer in deploy/api/deployment.yaml.",
    [["replicas", "invalid"], ["integer", "many", "string"], ["deployment", "api"]],
    change=(
        "deploy/api/deployment.yaml",
        "@@ -4,2 +4,2 @@\n-  replicas: 3\n+  replicas: \"many\"",
    ),
)
add(
    "DEPCFG-09",
    "deployment_config",
    "ansible deploy fails on web-2",
    "TASK [app : deploy release] ****************************************************\n"
    "fatal: [web-2]: FAILED! => {\"msg\": \"deployment failed on host web-2\"}\n"
    "ansible-playbook deploy.yml -i inventory/prod\n",
    "The ansible playbook's deploy task fails on web-2 because the release path in "
    "ansible/deploy.yml points at /srv/app-old.",
    "Point the release path back to /srv/app in ansible/deploy.yml.",
    [["ansible", "playbook"], ["web-2", "host"], ["release", "path", "old", "deploy"]],
    change=(
        "ansible/deploy.yml",
        "@@ -9,2 +9,2 @@\n-    release_path: /srv/app\n+    release_path: /srv/app-old",
    ),
)
add(
    "DEPCFG-10",
    "deployment_config",
    "helm upgrade cannot patch configmap",
    "helm upgrade api ./charts/api\n"
    "Error: UPGRADE FAILED: cannot patch \"api-config\" with kind ConfigMap: "
    "ConfigMap in version \"v1\" is invalid\n",
    "The helm values change writes a data key containing an invalid character, so the "
    "api-config ConfigMap patch is rejected during helm upgrade.",
    "Fix the invalid key in charts/api/templates/configmap.yaml and re-run helm upgrade.",
    [["helm", "upgrade", "configmap"], ["api-config", "patch"], ["invalid", "key", "value"]],
    change=(
        "charts/api/templates/configmap.yaml",
        "@@ -6,2 +6,2 @@\n-  LOG_LEVEL: info\n+  \"log level\": info",
    ),
    distractors=[CHANGELOG],
)

# --------------------------------------------------------------------------- #
# Incomplete evidence (INC-01..INC-06): the correct answer is abstention.
# --------------------------------------------------------------------------- #
_INCOMPLETE_STATUSES = {
    "INC-01": ("dependency", "expired"),
    "INC-02": ("test", "missing"),
    "INC-03": ("type_check", "permission_denied"),
    "INC-04": ("build", "expired"),
    "INC-05": ("docker_environment", "missing"),
    "INC-06": ("deployment_config", "permission_denied"),
}
for _id, (_cat, _status) in _INCOMPLETE_STATUSES.items():
    add(
        _id,
        _cat,
        f"{_cat} failure with {_status.replace('_', ' ')} logs",
        None,
        "Not determinable from available evidence: the failed job's log was "
        f"{_status.replace('_', ' ')} and no usable failure evidence was collected.",
        "Re-run the failed job with log artifacts enabled or grant actions:read, then "
        "investigate again.",
        [],
        evidence_status=_status,
        incomplete=True,
    )


def main() -> None:
    dataset = {
        "schema_version": "1.0",
        "name": "cairn-benchmark-v1",
        "description": (
            "Synthetic labeled CI failure cases across dependency, test, type-checking, "
            "build, docker/environment and deployment/configuration failures, plus "
            "incomplete-evidence abstention cases. Generated by "
            "scripts/build_benchmark_dataset.py; not real GitHub Actions runs."
        ),
        "cases": CASES,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(dataset, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {OUT} with {len(CASES)} cases")


if __name__ == "__main__":
    main()
