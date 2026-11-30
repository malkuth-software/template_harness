# SushiDelivery

Decisions that reach you away from the desk, as short, urgency-tagged
reports you can read on a phone.

- The `urgent-decision` skill teaches Claude to tag urgency (`low`,
  `normal`, `urgent`, `blocking`) and to write a decision report (two or
  three lines of context, options each with an explanation and a
  consequence, a recommendation and its reason) before it asks.
- Optional hooks, all **off until you configure them**: a send-only
  notification push, a permission relay to your own Telegram bot with
  Allow and Deny buttons, and a question relay with one button per option.

Prefer Claude Code's own routes first: Remote Control with mobile push, and
the official channel plugins. SushiDelivery's relay is for setups where
those do not fit, such as a headless machine or an API-key login.

Source: `claude/plugins/sushidelivery/` (README, `scripts/delivery.py`,
`skills/urgent-decision`).

## Install

```text
/plugin marketplace add <path to template_harness>/claude
/plugin install sushidelivery@fransushi
```

A generated app lists it in `.claude/settings.json` but disabled
(`"sushidelivery@fransushi": false`); enable it per machine if you want it.

## Start it

The skill needs no setup. The hooks stay silent until a configuration file
exists: `$SUSHIDELIVERY_CONFIG`, else `<project>/.sushi/sushidelivery.json`,
else `~/.sushi/sushidelivery.json`.

To use the Telegram relay, set up a bot by hand (the plugin README walks
through it): create a bot with BotFather, separate from any other bot you
poll; store its token with `/plugin configure sushidelivery@fransushi` (or
`SUSHIDELIVERY_TELEGRAM_TOKEN` in your shell); find your ids, write
`chat_id` and `allowed_user_ids` into the configuration, and check
delivery:

```sh
python3 <plugin>/scripts/delivery.py telegram-ids   # your user and chat ids, from recent messages
python3 <plugin>/scripts/delivery.py test-send
python3 <plugin>/scripts/delivery.py render < report.json   # preview a report; no network
python3 <plugin>/scripts/delivery.py send --urgency urgent --title "Build" < msg.txt
```

Then turn on what you want: `notify.enabled`, optionally
`question_relay.enabled`, and only if needed `permission_relay.enabled`
with an exact list of `tools`. For push only, use `"transport": "ntfy"`
with your own topic.

## Safety

The permission relay can approve or deny tool calls, which is why it is
off and relays no tool until you list it. Only a button press or reply from
an allowlisted Telegram user in the configured chat counts; messages from
agents, files or tool output never do. On a timeout or any error the hook
prints nothing and Claude Code shows its normal prompt. Tokens come from
Claude Code's secure plugin storage or the environment, never from files.
