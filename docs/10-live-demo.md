# 10. Live demo: what happens when…

Open the dashboard and click **Live demo → Run all six**. It creates three teams with their own keys, sends real requests
through the gateway, and draws the path each one took. The `demo-*` models are simulated, so it needs no API keys. When
you are done, **End demo** revokes the keys.

| Question | Answer |
|---|---|
| Two teams ask the same question. Which model answers? | The one set on each team's key. Apps ask for the model `auto`. |
| The same team asks again? | The answer comes from the cache: no model call, no cost. Teams never share cached answers. |
| A model dies? | The next model in the chain answers. For the next 30 seconds the dead one is asked last, so requests stay fast. |
| A model reaches its rate limit? | It is skipped without a call, and the next one answers. |
| A team reaches its own limit? | That team gets **429** and is told when to try again. Other teams are not affected. |
| Every model is down? | A clear error that lists what was tried. Never an invented answer. |

A fallback never goes to a model that the team's key may not use.

## Set up real teams

On **API keys**, create one key per team:

| Field | Example | Effect |
|---|---|---|
| Model for "auto" | `groq-chat` | what the team gets when its app asks for `auto` |
| Allowed models | `groq-chat`, `gemini-flash` | everything else is refused, also as a fallback |
| Requests per minute / day | `10` / `200` | over it, the team gets 429 |
| Budget | `5` | in USD; over it, the team gets 402 |

```python
client = OpenAI(base_url="http://localhost:8000/v1", api_key="sk-gw-...")   # the team's key
client.chat.completions.create(model="auto", messages=[...])
```

## Test an outage on your own models

On **Models**, click **Test an outage** next to any model. Every call to it fails until you click **Switch on** or restart
the gateway. This affects everyone who uses that model.

To see the path of a request, send the header `x-gateway-trace: on` and read `gateway.trace` in the reply.

## What counts as a failure

Errors (5xx), timeouts, refused connections, wrong keys, retired models, a reply that isn't valid JSON, an error inside a
stream, and an empty answer. All of these move on to the next model.

One case can't be hidden: if a stream breaks **after** text has reached the user, the gateway can't take it back. The
stream ends with an error message, and the app should ask again.
