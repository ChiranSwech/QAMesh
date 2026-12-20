# CI/CD और नोटिफ़ायर

## एग्ज़िट कोड

QAMesh मानक CI एग्ज़िट कोड का उपयोग करता है:

| कोड | अर्थ |
| :--- | :--- |
| `0` | पास (`passed` / `warn` / `skipped`) |
| `1` | टेस्ट असर्शन या SLA थ्रेशहोल्ड फ़ेलियर |
| `2` | कॉन्फ़िग, वैलिडेशन या इंजन रनटाइम एरर |
| `130` | `SIGINT` (`Ctrl+C`) या `SIGTERM` द्वारा बाधित |

## GitHub Actions स्टेप का उदाहरण

```yaml
- name: Run QAMesh suite
  run: uv run qamesh run --report-format html --report-out .qamesh/report.html

- name: Upload HTML report
  if: always()
  uses: actions/upload-artifact@v4
  with:
    name: qamesh-report
    path: .qamesh/report.html
```

## नोटिफ़ायर (`qamesh.notifiers`)

`qamesh.yaml` में `notifiers:` के अंतर्गत रन के बाद की नोटिफ़िकेशन कॉन्फ़िगर करें। हर नोटिफ़ायर `notify_on: always | on_failure | on_error` को सपोर्ट करता है।

| नोटिफ़ायर | मुख्य ऑप्शन | व्यवहार |
| :--- | :--- | :--- |
| `slack` | `webhook_url`, `notify_on` | Block Kit समरी कार्ड पोस्ट करता है |
| `teams` | `webhook_url`, `notify_on` | MS Teams Adaptive Cards v1.4 पोस्ट करता है |
| `jira` | `project_key`, `email` + `api_token` (या `bearer_token`), `notify_on` | `error_fingerprint` लेबल के आधार पर डुप्लिकेट हटाकर इश्यू बनाता है |
| `github` | `token`, `notify_on` | PR पर एक स्थायी समरी कमेंट बनाए रखता है |

रजिस्टर किए गए नोटिफ़ायर की सूची देखें:

```bash
uv run qamesh notifiers list
```

!!! warning "गोपनीय जानकारी को git से बाहर रखें"
    असली टोकन या वेबहुक URL को `qamesh.yaml` में कमिट न करें। गोपनीय वैल्यू लॉग, SQLite और रिपोर्ट में अपने-आप `***REDACTED***` के रूप में छिपा दी जाती हैं।
