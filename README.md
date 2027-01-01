<p align="center">
  <img src="https://raw.githubusercontent.com/bryggers/vink-homeassistant/main/custom_components/vink/brand/icon.png" width="88" alt="Vink for Home Assistant">
</p>

<h1 align="center">Vink for Home Assistant</h1>

[Vink](https://github.com/bryggers/vink) is a self-hosted app that brings alarms to your phone, shows what is wrong right now, silences alarms, and keeps a history. The app runs Vink on Home Assistant OS. The optional integration connects Vink with Home Assistant in both directions.

[Deutsche Kurzfassung](#deutsch)

## Vink als App installieren

[![Vink in Home Assistant öffnen](https://my.home-assistant.io/badges/supervisor_addon.svg)](https://my.home-assistant.io/redirect/supervisor_addon/?addon=fd31855b_vink&repository_url=https%3A%2F%2Fgithub.com%2Fbryggers%2Fvink-homeassistant)

1. Bestätige die Adresse von Home Assistant und tippe auf **Hinzufügen**. Wähle **Installieren**. Home Assistant baut die App auf deinem Gerät. Das kann einige Minuten dauern.
2. Öffne **Konfiguration**. Wähle einen Benutzernamen und ein Passwort mit mindestens zehn Zeichen. Tippe auf **Speichern**, dann auf **Info › Starten**.
3. Wähle **Benutzeroberfläche öffnen** und melde dich an. Leere danach das Passwortfeld in der App-Konfiguration, speichere und bestätige **Neu starten**. Dein Konto bleibt erhalten.

Falls der Link nicht funktioniert, füge unter **Einstellungen › Apps › App installieren › Menü › Repositorys** die Adresse `https://github.com/bryggers/vink-homeassistant` hinzu und wähle **Vink**.

Für Alarme aus Home Assistant brauchst du zusätzlich die Integration. Wenn Vink bereits auf einem anderen Rechner läuft, genügt die Integration.

[Schritt für Schritt vom ersten Konto bis zur Meldung aufs Handy](vink/DOCS.md)

## What you can do with the integration

- Let Home Assistant report problems to Vink: water, smoke, low batteries, devices that are offline, and whatever your automations find. This works without Prometheus or Alertmanager.
- React to alarms, for example with a red light when something critical happens.
- Silence everything during maintenance, with a switch, from an automation, or by voice.
- Get alarms even if Vink reaches no phone, or if Home Assistant does not reach Vink.
- Ask Assist whether anything is broken.

Changes in Vink arrive in Home Assistant right away through a live connection. If that is interrupted, the integration asks Vink every five minutes instead.

## Integration requirements

- Home Assistant 2026.12 or newer
- Vink 0.3 or newer

<!-- ha-marketplace:exclude-start -->
## Install the integration

### With the Marketplace

[![Open this integration in the Marketplace of your Home Assistant.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=bryggers&repository=vink-homeassistant&category=integration)

Or without the button:

1. Go to **Settings > Marketplace** and select **Add from link**.
2. Enter `https://github.com/bryggers/vink-homeassistant` and select **Add**. The Marketplace asks you to connect GitHub first if you haven't done that yet.
3. Open **Vink** in the list and install it.

### By hand

Copy `custom_components/vink` into the folder `custom_components` of your Home Assistant configuration, and restart Home Assistant.

<!-- ha-marketplace:exclude-end -->
## Setup

Go to **Settings > Devices & services > Add integration**, and select **Vink**.

If you already run Vink on your own server, for example in Docker, you can connect without copying a key.

1. Enter the address Home Assistant uses to reach Vink, for example `https://vink.example.net`. Leave **API key** blank.
2. Open the link in Home Assistant. If you use a different address in your browser, open Vink there and enter the six-digit number under **Home Assistant**.
3. Compare the numbers. Only if they match, select **Erlauben** (allow) in Vink. Then continue in Home Assistant. The number expires after five minutes.

If your version of Vink does not support approval, update it or enter an API key starting with `vink_` in step 1. Create it in Vink under **Einstellungen › Schlüssel** (settings, keys). Under **Wofür** (what for), choose **Home Assistant**. That gives it the scope `haushalt`.

### Connections

The next step offers two connections. Choose the connections you want. On a new Home Assistant without notification entities, make sure the fallback is off until you have a phone set up. You find the same step later under **Configure > Connections and fallback**.

- **If Vink reaches no phone, Home Assistant reports the alarm.** Choose one or more phones with the Home Assistant app. Vink then sends such alarms to a webhook of Home Assistant, which turns them into notifications. For that, Vink needs an address at which it reaches Home Assistant, and tries it out right away. Home Assistant also uses these phones on its own, see [If Vink cannot be reached](#if-vink-cannot-be-reached).
- **Connect Vink and Pleje with each other.** This is offered if the [Pleje integration](https://github.com/bryggers/pleje-homeassistant) is set up here as well. Vink then shows with an alarm which battery the device needs, and whether there is one in stock. If you like, Pleje reports overdue maintenance to Vink.

If both apps run on the same Home Assistant OS device, open **Apps** in Vink 0.6.5 or later and select **Verbinden** next to Pleje. Open Pleje 0.5.4 or later from the sidebar. If the numbers match, select **Erlauben** in Pleje. The apps exchange keys automatically.

If Vink runs elsewhere and Pleje runs as a Home Assistant app, its Supervisor hostname is usually private to Home Assistant. Make sure that connection is not ticked here. In the configuration of the Pleje app, turn on **Show disabled ports** under **Network** and publish `3000/tcp` on an unused LAN port such as `3100`. Then connect it from **Vink > Apps > Pleje** using the Home Assistant host’s LAN address and that port. Use a separate Pleje API key. A sidebar link is not an API address. [Step-by-step instructions in German](https://github.com/bryggers/vink/blob/main/docs/verbindungen.md).

### Settings

| Option | Default | |
|---|---|---|
| Length of maintenance | 60 minutes | For the switch, and wherever nobody says how long |
| Update interval without live connection | 300 seconds | Only counts while the live connection is down. With it, everything is reloaded every 30 minutes to be safe. |

## What Home Assistant reports

Automations report alarms with the action `vink.report_alarm`. That always works. Under **Configure > What Home Assistant reports**, you can have more reported automatically:

| Option | Default | Alarm |
|---|---|---|
| Binary sensors | none | As long as a sensor is on, or has been on for longer than the delay. Smoke, gas, carbon monoxide, moisture, and safety are critical, everything else is a warning. |
| Low batteries | off | One per device, below 10 %. It ends five points above that, so it does not come and go. |
| Devices that are offline | off | One per device of which nothing has been available for 60 minutes. If a whole integration has failed, there is one alarm for it instead of one for each device. |
| Repairs | off | Everything under **Settings > System > Repairs** that nobody has ignored. Critical ones are critical, errors are warnings, and warnings are infos. |

Phones with the Home Assistant app never count as low or offline, and you can exclude other devices. The texts are in German if Home Assistant is, and otherwise in English.

### Restarts

A restart neither starts nor ends an alarm. Home Assistant remembers what it has reported, and sends nothing until three minutes after its start, when all entities have had the time to come back. A sensor that is unknown or unavailable changes nothing. A repair that its integration has not mentioned again stays for up to an hour. Alarms from actions stay until they are resolved or expire.

### If Vink cannot be reached

Home Assistant keeps the alarms and tries again. If you have chosen phones for the fallback, every new critical alarm and every new warning goes to them after a minute, once. After a start of Home Assistant, that minute begins when the three minutes are over. If the alarm ends before Vink is back, they hear about that too. When Vink is back, it gets the complete list and reports what is new to it, so you may hear about the same alarm a second time.

This is also why the entry in Home Assistant loads even if Vink does not answer.

The notifications on the phones have a title and a text, but no severity, and a tap does not open the alarm.

## Entities

Everything belongs to one device per Vink server.

| Entity | |
|---|---|
| Sensor **Active alarms** | Without silenced ones. The attribute `alarms` lists up to ten, the worst first, with `title`, `text`, `severity`, `since`, and `link`. |
| Sensor **Critical alarms** | |
| Sensor **Silenced alarms** | Disabled by default |
| Binary sensor **Alarm** | On while there is an active alarm that is not silenced |
| Binary sensor **Critical alarm** | The same for critical ones |
| Binary sensor **Live connection** | Diagnostic, disabled by default |
| Event **Notification** | Everything Vink sends to phones, see below |
| Switch **Maintenance** | Silences everything but critical alarms. It turns off by itself when the time is over. The attributes are `until`, `reason`, and `include_critical`. |

## Events

The event entity **Notification** has the event types `critical`, `warning`, `info`, and `resolved`. All details from Vink are attributes, with the German names of its API: `name`, `titel`, `text`, `schwere`, `feuernd`, `behoben`, `alarm_ids`, and `link`.

The same data is fired on the event bus as `vink_event`, with the type as `event_type`, and with `entry_id` and `instance_id`. Silenced alarms appear in neither.

## Actions

| Action | |
|---|---|
| `vink.report_alarm` | Report an alarm with `title`, `message`, and `severity` (`critical`, `warning`, or `info`), or update one. Optional: `alarm_id`, `name`, `link`, `device_id` or `entity_id`, and `expires_hours` |
| `vink.resolve_alarm` | End reported alarms by `alarm_id` or `name`. It is fine if there are none |
| `vink.silence_alarm` | Silence an alarm by its `alarm_id` in Vink, or all with a `name`, for a `duration`. With the `scope` `all`, all alarms of the same kind are silenced |
| `vink.remove_silence` | Make alarms loud again by `silence_id` |
| `vink.start_maintenance` | Silence everything but critical alarms, optionally with `duration`, `reason`, and `include_critical` |
| `vink.end_maintenance` | End that early |
| `vink.get_alarms` | Return alarms, silences, and the maintenance that is on, with `state: all` also resolved alarms of the last `days` |

With more than one Vink server, also set `entry_id`. The responses contain the fields of the Vink API, which are in German.

Some advice for `vink.report_alarm`:

- `alarm_id` is any text of your choice. Reporting the same ID again updates the alarm. If you leave it out, it is made from the name and the device or entity.
- `title` says what kind of problem it is, `message` what exactly is wrong. Vink bundles alarms with the same `name` under one title, so put changing values into the message. Without a `name`, it is made from the title.
- The action does not wait for Vink. It succeeds even if Vink cannot be reached.

## Assist

These sentences work with the assistant built into Home Assistant, in English and German:

- "Are there any alarms?"
- "What is broken?"
- "Start maintenance for two hours in Vink"
- "End maintenance in Vink"

For your own sentences there are the intents `VinkActiveAlarms`, `VinkStartMaintenance` (with the slot `duration`), and `VinkEndMaintenance`.

## Examples

Entity IDs depend on your language and on the name of your household in Vink, so adjust them.

Turn on a red light when something critical happens:

```yaml
triggers:
  - trigger: event.received
    target:
      entity_id: event.vink_notification
    options:
      event_type: critical
actions:
  - action: light.turn_on
    target:
      entity_id: light.hallway
    data:
      color_name: red
      brightness_pct: 100
```

Report an alarm of your own, and end it when everything is fine again:

```yaml
triggers:
  - trigger: numeric_state
    entity_id: sensor.freezer_temperature
    above: -12
    for: "00:10:00"
    id: too_warm
  - trigger: numeric_state
    entity_id: sensor.freezer_temperature
    below: -15
actions:
  - if:
      - condition: trigger
        id: too_warm
    then:
      - action: vink.report_alarm
        data:
          alarm_id: freezer
          title: Freezer too warm
          message: "{{ states('sensor.freezer_temperature') }} °C"
          severity: critical
          entity_id: sensor.freezer_temperature
    else:
      - action: vink.resolve_alarm
        data:
          alarm_id: freezer
```

Keep quiet while a server is being updated. If something goes wrong, the maintenance ends on its own:

```yaml
triggers:
  - trigger: time
    at: "03:00:00"
conditions:
  - condition: state
    entity_id: update.server
    state: "on"
actions:
  - action: vink.start_maintenance
    data:
      duration: "00:30:00"
      reason: Update of the server
  - action: update.install
    target:
      entity_id: update.server
  - action: vink.end_maintenance
```

## Troubleshooting

- **"There is no Vink at this address"**: Something else answers there, or the server is too old and has no `/api/v1/` yet.
- **"This API key may do too little"**: Create a key in Vink with **Home Assistant** under **Wofür** (scope `haushalt`). One that can only read (`lesen`) or only report (`melden`) is not enough.
- **"Vink did not reach Home Assistant at this address"**: The address has to work from the Vink server, not from your browser. If Vink runs in a container, `localhost` and names ending in `.local` do not work there. A login page in front of Home Assistant is in the way as well.
- **An alarm does not show up in Vink**: After a start of Home Assistant it takes three minutes. After that, look for "Vink does not take the alarms of Home Assistant" in the log.
- **Changes arrive late**: Enable the binary sensor **Live connection**. If it is off, a proxy between Home Assistant and Vink may be holding back the event stream (`/api/v1/ereignisse`).
- **The connection to Pleje is not offered, although it does not work**: It is only offered while Vink has none. Disconnect Pleje in Vink first.

For a bug report, download the diagnostics from the menu of the integration. They contain numbers and versions, but no keys, no webhook, and no names of alarms, devices, or people.

## Known limitations

- An alarm that starts within three minutes after a start of Home Assistant is only sent when they are over. This also applies to smoke and water, so do not rely on Home Assistant alone for those.
- A binary sensor is an alarm while it is on. For one that is on when all is well, such as a connection, create a template sensor that turns it around.
- Low batteries and offline devices are only noticed for entities that belong to a device. For anything else, use `vink.report_alarm`.
- Vink takes 500 alarms from Home Assistant at most. If there are more, it gets the worst ones.
- If the address of Home Assistant changes, open **Configure > Connections and fallback** and save the new one. Otherwise, Vink no longer reaches the webhook.
- While the entry is disabled, nobody listens to the webhook, and Vink does not notice that. If you do not want the fallback anymore, turn it off under **Configure > Connections and fallback**.
- Titles and messages from Vink are not translated.

## Removal

Delete the entry under **Settings > Devices & services > Vink**. This resolves all alarms Home Assistant has reported, and tells Vink to forget the webhook. If Vink cannot be reached at that moment, disconnect Home Assistant there by hand under **Apps**, and revoke its key under **Einstellungen › Schlüssel**. Only then the alarms it has reported end. Then remove **Vink** in the Marketplace, or delete the folder `custom_components/vink`, and restart Home Assistant.

A connection between Vink and Pleje stays, because both talk to each other directly. You can disconnect them in either app.

## Development

```shell
python3.14 -m venv .venv && . .venv/bin/activate
pip install -r requirements_test.txt
ruff check . && ruff format --check . && mypy
pytest -n auto --cov
```

Der App-Test braucht Node.js 26, PostgreSQL 18 mit Server und Kommandozeilenprogrammen im Suchpfad sowie den gebauten [Server 0.6.8](https://github.com/bryggers/vink/tree/v0.6.8/app) mit seinen Abhängigkeiten. Führe `node --test tests/app.mjs` als normaler Benutzer aus. Standardmäßig liegt der Server unter `../vink/app`. Mit `APP_DIR` kannst du einen anderen absoluten Pfad angeben. Der Test legt eine eigene Datenbank im temporären Verzeichnis an.

## Deutsch

[Vink](https://github.com/bryggers/vink) ist eine selbst gehostete App, die Alarme aufs Handy bringt, anzeigt, was gerade nicht stimmt, Alarme stummschaltet und sie im Verlauf behält. Diese Integration verbindet sie in beide Richtungen mit Home Assistant, komplett mit deutscher Oberfläche.

**App:** [Vink auf Home Assistant OS installieren](#vink-als-app-installieren). Läuft Vink schon auf einem eigenen Server, reicht die Integration.

**Integration einrichten:** Unter **Einstellungen > Marketplace** auf **Über Link hinzufügen** tippen, `https://github.com/bryggers/vink-homeassistant` eintragen und **Vink** installieren. Dann unter **Einstellungen > Geräte & Dienste** die Integration **Vink** hinzufügen. Gib die Adresse deines Vink-Servers ein und lass das Schlüsselfeld leer.

Öffne den Link in Home Assistant. Nutzt du im Browser eine andere Adresse, öffne Vink dort und gib unter **Home Assistant** die sechsstellige Zahl ein. Vergleiche die Zahlen. Tippe nur bei gleicher Zahl in Vink auf **Erlauben** und gehe dann in Home Assistant weiter. Die Zahl gilt fünf Minuten.

Bei älteren Versionen kannst du stattdessen einen Schlüssel eingeben. Den legst du in Vink unter **Einstellungen › Schlüssel** an, bei „Wofür“ wählst du **Home Assistant**.

**Leerer Start und Mischbetrieb.** Ohne eingerichtetes Handy muss der Ersatzweg zunächst aus sein. Laufen beide Apps auf demselben Gerät, kannst du [Vink und Pleje mit einer Zahl verbinden](vink/DOCS.md#pleje-auf-demselben-gerät). Läuft nur Pleje als Home-Assistant-App, schalte in deren Konfiguration unter **Netzwerk** die Option **Deaktivierte Ports einblenden** ein und gib für `3000/tcp` einen Port im Heimnetz frei, etwa `3100`. Verbinde Pleje in Vink unter **Apps** mit der LAN-Adresse des Home-Assistant-Rechners, dem freigegebenen Port und einem eigenen Pleje-Schlüssel.

**Home Assistant meldet an Vink:** Automationen melden Alarme mit der Aktion „Alarm melden“ und beenden sie mit „Alarm beheben“. Unter **Konfigurieren > Was Home Assistant meldet** kommen auf Wunsch ausgewählte Binärsensoren, schwache Batterien, Geräte ohne Verbindung und Reparaturen dazu. Ein Neustart löst nichts aus und beendet nichts: Gesendet wird erst drei Minuten nach dem Start.

**Ersatzweg:** Erreicht Vink kein Handy, kann Home Assistant den Alarm an die Handys schicken, die du bei der Einrichtung auswählst. Dieselben Handys klingeln auch, wenn ein neuer kritischer Alarm oder eine Warnung aus Home Assistant eine Minute lang nicht bei Vink ankommt.

**Vink in Home Assistant:** Es gibt Sensoren für aktive und kritische Alarme, ein Ereignis für jede Mitteilung und den Schalter „Wartung“, der von selbst wieder ausgeht. Dem Sprachassistenten kannst du zum Beispiel sagen:

- „Gibt es Alarme?“
- „Was ist kaputt?“
- „Starte Wartung für zwei Stunden in Vink“

## License

AGPL-3.0-or-later, see [LICENSE](LICENSE). Parts of the integration come from [styr-homeassistant](https://github.com/sty-re/styr-homeassistant), under the same license. The bell in the icon is from [Framework7 Icons](https://github.com/framework7io/framework7-icons), © 2016 Vladimir Kharlampidi, MIT.
