## 0.6.10

„Aufheben“ gilt sofort, und „Rückgängig“ holt die Stummschaltung bis zum bisherigen Ende zurück. Das geht am Alarm, an der Regel, unter „Stumm“ und bei abgesagten Wartungen.

- Wartungen, deren Teile zu verschiedenen Zeiten enden, lassen sich ebenfalls aufheben.
- Hauptknöpfe sind auch im Dunkeln kräftig, beim Warten werden sie grau.
- Ein Rahmen zeigt, wenn du die Suche mit der Tastatur auswählst.

## 0.6.9

Neue Home-Assistant-Zugänge sehen Alarmzahlen, Schwere und Systemstatus und können eigene Alarme melden und beheben. Unter **Einstellungen › Schlüssel** legst du weitere Rechte fest. Bisherige Zugänge behalten ihre Rechte.

- Der Ersatzweg zu Home Assistant überträgt mit Freigabe auch Grafana-Details. Bei Gruppen zählt die Schwere der noch offenen Alarme.
- Vink erkennt wiederholte Zustellversuche zwölf Stunden lang. Eine verspätete Entwarnung verdeckt keinen neuen Alarm.

## 0.6.8

- Wenn Vink in Docker läuft, kannst du die Integration ohne Kopieren eines Schlüssels einrichten. Gib die Adresse von Vink ein und lass das Schlüsselfeld leer. Vergleiche die sechsstellige Zahl in beiden Apps und bestätige den Zugriff innerhalb von fünf Minuten.

## 0.6.7

Fehlt Pleje unter **Profilbild › Apps**, weil es noch startet? Öffne **Apps** erneut, sobald beide Apps laufen. Vink sucht sofort wieder nach Pleje. Du musst keine Minute mehr warten.

## 0.6.6

Nach dem Trennen erscheint Pleje wieder unter **Gefunden**, ohne dass du die Seite neu öffnen musst. Mit Pleje ab 0.5.5 entfällt auch die falsche Warnung über einen ungültigen Schlüssel.

Zum Verbinden unter **Profilbild › Apps** bei Pleje auf **Verbinden** tippen. Zeigen beide Apps dieselbe Zahl, in Pleje **Erlauben** wählen. Bestehende Verbindungen bleiben erhalten.

## 0.6.5

- Installiere Vink direkt über das Repository in Home Assistant OS. Lege vor dem Start unter **Konfiguration** das erste Konto an.
- Wähle beim ersten Öffnen, welche App Alarme schicken soll. Vink findet Pleje auf demselben Gerät.
- Eine Sicherung der App enthält die Datenbank und die Schlüssel für Mitteilungen. Nach dem Wiederherstellen meldest du dich neu an.

Die Integration für Alarme aus Home Assistant hat eine eigene Versionsnummer. Sie bleibt auf 0.1.2.
