# ADR-005: Claude Agent SDK on the user's own plan

## Status
Accepted (2026-12-17, after [S0.3](../spikes/S0.3-models.md)). No built-in tool was reachable and the user's Claude Code settings had no effect. Plan status, window and reset time arrive in every session. The limit-reached state was not triggered, so S2.1 tests it with recorded events. One required setting changed: the second barrier is a `PreToolUse` hook, not `can_use_tool`.

## Date
2026-12-17, rewritten the same day after the user set a zero-cost requirement

## Context
The user wants to build and run ARK for free and has one subscription, Claude Pro. The earlier version of this record chose the pay-per-use Anthropic API, budgeted at $435.

What the sources say, checked on 2026-12-17:

- Agent SDK use while signed in with a Claude plan [draws on the plan's limits](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan). Pro has a five-hour and a weekly limit, and no monthly API credit.
- A product [may not offer claude.ai login](https://code.claude.com/docs/en/legal-and-compliance) to other people. Plan limits assume ordinary individual use. Personal tools are not mentioned by name.
- The SDK can run with [every built-in tool removed](https://code.claude.com/docs/en/agent-sdk/custom-tools.md), and [reports](https://code.claude.com/docs/en/agent-sdk/python.md) plan status, reset times and usage.
- Free APIs have shrunk. GitHub Models [has been retired](https://docs.github.com/en/github-models/use-github-models/prototyping-with-ai-models). Mistral [offers no free API use](https://docs.mistral.ai/deployment/laplateforme/tier/). Cerebras is a [30-day, $5 trial needing a payment method](https://inference-docs.cerebras.ai/support/rate-limits). Groq's published [8,000 tokens a minute](https://console.groq.com/docs/rate-limits) is less than one of our coding prompts. OpenRouter allows [50 free requests a day](https://openrouter.ai/docs/api/reference/limits.md), about two coding tasks.

## Decision
- All reasoning and coding runs through the Claude Agent SDK, signed in with the user's own plan, behind the `AgentRunner` port.
- The SDK supplies the conversation loop. ARK supplies every tool, and those tools act only in the sandbox. Required settings are in [ARCHITECTURE §7.2](../../ARCHITECTURE.md#72-running-the-agent-sdk-safely).
- ARK is for the plan's owner only. It never handles anyone's Claude login.
- An optional free helper for small text jobs sits behind a separate, much smaller port, `TextHelper` ([ADR-017](ADR-017-model-roles.md)).

**S0.3 must prove** that no built-in tool is reachable, that the user's own Claude Code settings have no effect, and that plan limits can be detected. If the first fails, stop and choose again.

## Alternatives considered

### Pay-per-use Anthropic API
- Pros: full control of every request; no weekly limit
- Cons: costs money
- Rejected: conflicts with the user's requirement. The port allows it later.

### Free APIs as the main models
- Pros: no link to one plan
- Cons: the limits above, frequent changes, weaker coding in most cases, training on prompts in Google's free tier, and a coding loop we would have to write
- Rejected as the main route. This is the fallback if plan use stops being allowed.

### LiteLLM as a gateway across free providers
- Pros: one interface for many providers
- Cons: its PyPI package was compromised twice in 2026, in [March](https://www.helpnetsecurity.com/2026/03/25/teampcp-supply-chain-attacks/) and [October](https://docs.litellm.ai/blog/security-incident-oct-21-2026), and its job is to hold credentials
- Rejected

### Unofficial free gateways that pool keys
- Rejected: they see all content, often break providers' terms, and can vanish

### Running the Claude Code command line directly
- Pros: the same plan and the same engine
- Cons: text output to parse, and less control over tools
- Rejected: the SDK is the supported way to do this

## Consequences
- No running cost, and less to build: ARK no longer needs its own loop.
- ARK is slower, pauses at limits, and shares them with the user's other Claude use.
- ARK depends on a policy that Anthropic planned to change in June 2026 and then paused. This is the plan's largest outside risk.
- The SDK bundles the Claude Code program, which runs on the host. Its version is pinned, and the self-test repeats after each update.
- ARK cannot approve each request in advance, only cap sessions ([ADR-018](ADR-018-plan-limits.md)).
