# Cypress and Robot Framework Integrations

QAMesh can run existing Cypress or Robot Framework suites and normalize their JUnit-compatible
XML results. The suite keeps its own language, packages, browser setup, and libraries. QAMesh
imports only report files that the configured command created or updated during that run, so an
old report left in the workspace cannot be mistaken for fresh results.

## Cypress

Cypress includes a JUnit reporter. Use a per-spec report name so parallel or sequential spec runs
do not overwrite one another. This command uses Node directly, which works with QAMesh's argv-only
runner contract on Windows and Unix-like systems:

```yaml
engines:
  cypress:
    enabled: true
    options:
      command:
        - node
        - node_modules/cypress/bin/cypress
        - run
        - --reporter
        - junit
        - --reporter-options
        - mochaFile=reports/TEST-[hash].xml
      working_dir: "."
      report_globs:
        - "reports/TEST-*.xml"
```

Run it with:

```bash
uv run qamesh run --engine cypress --suite web-regression
```

Cypress uses the existing project's browser and configuration. Install Cypress in that project and
configure the reporter output path there; QAMesh does not add Cypress or Node.js dependencies.

## Robot Framework

Robot Framework can emit an xUnit-compatible report with `--xunit`. Its output file is relative to
`--outputdir` unless an absolute path is supplied:

```yaml
engines:
  robotframework:
    enabled: true
    options:
      command:
        - python
        - -m
        - robot
        - --outputdir
        - reports
        - --xunit
        - TEST-robot.xml
        - tests
      working_dir: "."
      report_globs:
        - "reports/TEST-robot.xml"
```

Run it with:

```bash
uv run qamesh run --engine robotframework --suite acceptance
```

Robot Framework can exercise web, API, and mobile systems through its libraries, so its QAMesh
layer is `core`. Test names remain available for configured Xray or TestRail identity mappings.
QAMesh does not install Robot Framework or its libraries.

## Shared runner contract

Both integrations use an argument array and a report glob relative to `working_dir`. QAMesh passes
the run and trace IDs, suite name, environment, artifact directory, engine name, and test filters to
the suite as environment variables. The execution timeout and cancellation lifecycle apply to the
configured command. JUnit XML size and DTD/entity safeguards apply to Cypress and Robot Framework
reports too.

See the [Selenium and Appium guide](selenium-appium.md) for the same contract with Java, Python,
and mobile suites.

## Optional sandbox smoke tests

To check a real Cypress or Robot Framework toolchain, set `QAMESH_SANDBOX_CYPRESS_COMMAND` and
`QAMESH_SANDBOX_CYPRESS_JUNIT`, or `QAMESH_SANDBOX_ROBOT_COMMAND` and
`QAMESH_SANDBOX_ROBOT_XUNIT`. Each report glob must be relative to its optional `*_CWD` directory.
Then run the opt-in tests:

```bash
uv run pytest -o addopts="-ra --strict-markers" -m sandbox_smoke -v
```

Set `QAMESH_REQUIRE_SANDBOX_SMOKE=1` in CI when missing smoke-test configuration should fail the
job instead of skipping.
