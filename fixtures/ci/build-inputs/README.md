# Build-tool and container build log fixtures

Synthetic local inputs for `cairn investigate --build-log` and
`cairn investigate --container-log`. They are read only by tests and CLI
examples, never by the offline demo (`fixtures/ci/failed-workflow` stays the
scripted demo source).

- `build.log` is a synthetic Maven log ending in a compilation failure
  (`[ERROR] COMPILATION ERROR`, `cannot find symbol`, `BUILD FAILURE`).
  `src/cairn/build_inputs.py` detects tool `maven`, extracts the bounded error
  lines and the deterministic classifier reports category `build`.
- `container.log` is a synthetic BuildKit container build log whose
  `[2/3] RUN npm ci` step fails (`ERROR: failed to solve: ...`). It is detected
  as tool `buildkit` with failed step `[2/3] RUN npm ci` and classifies as
  `docker_environment`.
