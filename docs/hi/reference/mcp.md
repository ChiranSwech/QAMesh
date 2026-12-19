# MCP सर्वर (IDE AI कंट्रोल प्लेन)

IDE AI असिस्टेंट को डिटरमिनिस्टिक डिस्कवरी, एक्ज़ीक्यूशन, फ़ेलियर जांच और लेयर के पार कोरिलेशन उपलब्ध कराने के लिए वैकल्पिक MCP एक्स्ट्रा (`qamesh[mcp]`) इंस्टॉल करें।

## सर्वर शुरू करें

=== "लोकल stdio"

    ```bash
    uv run qamesh mcp serve
    ```

=== "साझा HTTP (होस्ट अलाउलिस्ट और Bearer टोकन के साथ)"

    ```bash
    uv run qamesh mcp serve --transport streamable-http --host 0.0.0.0 --port 8765 --allowed-host qa.internal --auth-token "$QAMESH_TOKEN"
    ```

## `.mcp.json` का उदाहरण

```json
{
  "mcpServers": {
    "qamesh": {
      "command": "uv",
      "args": ["run", "qamesh", "mcp", "serve", "--config", "qamesh.yaml"]
    }
  }
}
```

## परमिशन प्रोफ़ाइल

`qamesh.yaml` में `mcp.permission_profile` सेट करें:

- **`read_only`:** केवल निरीक्षण, ट्रेंड, फ़्लेकीनेस, रूट डिस्कवरी और फ़ेलियर क्लस्टरिंग।
- **`execute`:** सूट/टेस्ट/a11y/`k6`/evals/एक्सप्लोरेशन चलाता है और बिना ओवरराइट किए रिपोर्ट जनरेट करता है।
- **`author`:** कंपाइल किए गए टेस्ट ड्राफ़्ट को अनुमोदित टेस्ट डायरेक्टरी में लिखने और आउट-ऑफ़-बैंड `approval_token` के साथ हीलिंग प्रस्ताव लागू करने की अनुमति देता है।
