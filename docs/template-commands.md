# Template commands (HassIL)

Common commands ("turn on the lights in the bedroom", "start the vacuum") can
run with no translation, no fast-path call and no LLM call. Gosling matches the
user's own words against Home Assistant's sentence templates (the
[home-assistant/intents](https://github.com/home-assistant/intents) project,
via the `hassil` matcher): in English, and with the language layer on in
every language listed under `languages` that Home Assistant has templates
for. A match runs one of your `ai_*` scripts or
automations through the usual `trigger_action` path, so the AI switch, the
audit log and the confirmation reply all work as for any other action.

Everything is set up in the Home Assistant UI. There is no config file.

## Turning it on

In the add-on options:

- `hassil_enabled: true`
- `allow_actions: true` (template commands only ever trigger actions)
- With the language layer off, only English sentences are matched. Turn the
  language layer on to match every language in `languages`.

## Declaring which action answers which command

Add an `INTENT:` line to the description of the `ai_*` script or automation
that should answer the command (Settings → Automations & Scenes → Scripts →
the script → ⋮ → Rename / edit description, or in YAML):

```yaml
alias: "AI Action: Lights On"
description: >-
  Turns on the lights in a room.
  INTENT: HassTurnOn domain=light room={area}
  NEEDLE: Turn on the lights in a room.
fields:
  room:
    ...
```

The line is the marker `INTENT:`, a Home Assistant intent name, then
`key=value` pairs with no spaces inside a pair:

| Pair | Meaning |
|---|---|
| `domain=light` | Only when the sentence is about this domain ("the lights"). |
| `name=vacuum.robot` | Only when the sentence names this entity. Only entities named in some `INTENT:` line can be matched by name. |
| any other `field=value` | A script field. `{area}` is the matched room's area id, `{brightness}` the matched percentage; anything else is passed as written. |

Punctuation right after a value (`room={area}.`) is ignored. A line with a
malformed value (`room={area`), or with fields the action does not take (a
misspelled script field, or any field on an automation, which takes none), is
reported in the add-on log and never runs.

A description can carry several `INTENT:` lines (one per command the action
answers). The lines are for the agent only: they are removed before the
description reaches the fast path. Gosling re-reads the descriptions every 5
minutes, so an edit takes effect without a restart.

### Examples

```text
INTENT: HassTurnOn domain=light room={area}
INTENT: HassTurnOff domain=light room={area}
INTENT: HassLightSet room={area} percentage={brightness}
INTENT: HassVacuumStart name=vacuum.robot room=all
INTENT: HassVacuumReturnToBase name=vacuum.robot
```

Useful intents: `HassTurnOn`, `HassTurnOff`, `HassLightSet` (brightness),
`HassVacuumStart`, `HassVacuumReturnToBase`, `HassVacuumCleanArea`,
`HassSetPosition`. The full list, with the sentences each one understands per
language, is in the
[intents repository](https://github.com/home-assistant/intents/tree/main/sentences).

## When a command runs

- The whole sentence has to match one of Home Assistant's templates. "Turn on
  the lights when I get home" matches no template, so it goes to the agent,
  which can schedule it.
- Exactly one `INTENT:` line may apply. If two do, nothing runs and the agent
  handles the message. A turned-off automation still counts here (so it can
  make a sentence ambiguous), but it never runs.
- A room the sentence names is never ignored. A line that doesn't pass
  `{area}` (a whole-home action, or one named device) applies only when the
  device it names is in that room: "turn on the bedroom fan in the kitchen"
  does not run the bedroom fan.
- The sentence must name one thing. If two devices (or two rooms) share a
  name or alias, nothing runs and the agent handles the message.
- Every `{slot}` in the line must be filled. "Turn off the lights" with no
  room works from a voice satellite (its area is used) and falls through from
  the chat UI.
- A slightly misheard device or room name ("roborok", "bedrom") is corrected
  when it is close to exactly one known name. Only the words where the
  template expects a name are corrected, and only words of five letters or
  more, so "turn off all lights" never becomes "turn off hall lights".

Anything else goes on to the fast path and the LLM as usual.

## Names

Room and device names come from Home Assistant's area and entity registries:
the name and every alias. For languages that change a word's ending ("in the
kitchen"), add those forms as aliases in the HA UI; see
[language-names.md](language-names.md).

## Checking it

The add-on log lists the intents loaded per language whenever the declared
set changes (`hassil: loaded intents …`). Requests answered this way show
the path `hassil` in the Metrics tab.
