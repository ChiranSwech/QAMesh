# Selenium and Appium Suite Integrations

QAMesh can run an existing Selenium or Appium test command and normalize its JUnit XML reports
into the shared event model. The test suite remains in its existing language and runner. QAMesh
does not install Selenium, Appium, Java, Node.js, or an Appium server as core dependencies.

## Selenium

Add an engine configuration with an argument array and report glob:

```yaml
engines:
  selenium:
    enabled: true
    options:
      command: ["mvn", "test"]
      working_dir: "."
      report_globs:
        - "target/surefire-reports/TEST-*.xml"
      device_info:
        browser: "chrome"
        execution: "selenium-grid"
```

QAMesh runs the command without a shell and passes `QAMESH_RUN_ID`, `QAMESH_TRACE_ID`,
`QAMESH_SUITE_NAME`, `QAMESH_ENVIRONMENT`, `QAMESH_ARTIFACTS_DIR`, `QAMESH_ENGINE`, and
`QAMESH_TEST_FILTERS` (a JSON array). It then parses every matched JUnit report. A Python suite can
use a command such as `["python", "-m", "pytest", "--junitxml=reports/selenium.xml"]`; configure
the matching report glob in the same options block.

```bash
uv run qamesh run --engine selenium --suite web-regression
```

## Appium

Appium suites use the same contract, attributed to the mobile layer. For a Java suite:

```yaml
engines:
  appium:
    enabled: true
    options:
      command: ["mvn", "test"]
      working_dir: "."
      report_globs:
        - "target/surefire-reports/TEST-*.xml"
      device_info:
        platform: "android"
        device_profile: "pixel-api-35"
```

The Appium server, driver, device, and language-specific client remain managed by the existing
suite or CI job. `device_info` is copied to normalized events so reports can retain the selected
platform and device profile.

```bash
uv run qamesh run --engine appium --suite android-regression
```

## Runner contract and boundaries

- `command` is an argument array. QAMesh does not invoke a shell or perform string expansion.
- Report globs must be relative to `working_dir`; symlink reports and paths escaping that directory
  are rejected. XML size limits and DTD/entity rejection follow the JUnit importer safeguards.
- QAMesh respects the execution timeout and cancellation lifecycle. Runner output is redacted and
  attached as a log only when needed to explain a runner or report error.
- JUnit test properties named `test_id`, `xray_test_key`, `testrail_case_id`, `requirement_id`, or
  `requirement_ids` are preserved for test-management mapping.
- QAMesh associates each imported event with the QAMesh run trace ID. Propagation from the test to
  the application under test still depends on instrumentation in the suite or target service.
- Existing suites can also be run outside QAMesh and imported with `qamesh import --format junit`.

The integration uses no framework-specific runtime dependency. Install the project in editable or
package mode after adding the engine entry points, then verify discovery with
`qamesh engines list`.
