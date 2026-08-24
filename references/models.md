# Model selection for voice control

Voice interaction rewards low first-token latency and reliable tool calling,
not long reasoning traces.

## Recommended profile

- OpenAI-compatible Chat Completions API
- flash/low-latency model
- thinking/reasoning disabled
- tool calling supported
- short Chinese response

Example:

```dotenv
AGENT_BASE_URL=https://api.deepseek.com
AGENT_MODEL=deepseek-v4-flash
AGENT_THINKING=disabled
```

Provider model IDs and availability change. Treat the example as a profile,
not a permanent benchmark. An installer should verify the chosen model with:

1. one plain question;
2. one HA read tool call;
3. one harmless allow-listed HA write;
4. no `reasoning_content` leakage;
5. acceptable end-to-end latency on the target host.

Avoid Pro, reasoning, high-thinking, and large deliberative models for routine
switches. If a provider ignores `thinking: {type: disabled}`, select a faster
non-reasoning model or a provider that honors the setting.
