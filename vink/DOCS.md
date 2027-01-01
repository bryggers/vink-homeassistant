# Vink in Home Assistant OS

Vink sammelt Alarme und meldet sie auf dem Handy. Die App bringt ihre eigene Datenbank mit. Damit Home Assistant selbst Alarme meldet, richte danach die Integration ein.

Unter HTTP geht dein Passwort unverschlüsselt durchs Heimnetz. Sind dort fremde Geräte, richte vor der Anmeldung [HTTPS](#https-und-mitteilungen) ein.

## Das erste Konto anlegen

1. Öffne in Home Assistant **Einstellungen › Apps › Vink › Konfiguration**.
2. Wähle einen Benutzernamen mit 2 bis 40 Zeichen und ein eigenes Passwort mit mindestens 10 Zeichen. Erlaubt sind im Namen Buchstaben, Ziffern, Punkt, Binde- und Unterstrich. Tippe auf **Speichern**.
3. Wechsle zu **Info**. Lass **Beim Systemstart starten** an und tippe auf **Starten**. Vink legt das Konto an, bevor jemand die Seite öffnen kann.
4. Tippe auf **Benutzeroberfläche öffnen** und melde dich mit diesem Konto an.
5. Leere danach das Passwortfeld in der App-Konfiguration von Home Assistant und tippe auf **Speichern**. Bestätige **Neu starten**. Bis dahin steht das Passwort auch in den Einstellungen und in Sicherungen. Dein Konto bleibt erhalten. Das Passwort änderst du in Vink unter **Einstellungen › Profil**.

**Wechsel vom lokalen Testpaket**

Sichere die lokale App und stoppe sie, bevor du die GitHub-App startest. Beide nutzen im Heimnetz Port 3300. Home Assistant legt für die GitHub-App eine eigene Datenbank an. Konten, Schlüssel und Alarmverlauf werden beim Wechsel nicht automatisch übertragen.

## Alarme aus Home Assistant

1. Öffne in Vink **Einstellungen › Apps › Home Assistant › Integration einrichten**. Installiere [Vink im Marketplace](https://my.home-assistant.io/redirect/marketplace_repository/?owner=bryggers&repository=vink-homeassistant&category=integration). Starte Home Assistant neu, falls es dich darum bittet.
2. Wähle unter **Einstellungen › Geräte & Dienste › Integration hinzufügen** den Eintrag **Vink**. Gib die Adresse ein, unter der Home Assistant Vink erreicht, etwa `http://192.168.1.20:3300`. Lass den Schlüssel leer.
3. Öffne den Link in Home Assistant. Vergleiche die Zahlen. Hast du die Einrichtung selbst gestartet und stimmen die Zahlen überein, wähle in Vink die Freigaben und tippe auf **Erlauben**. Bestätige innerhalb von fünf Minuten in Home Assistant.
4. Ist noch kein Handy mit der Home-Assistant-App verbunden, lass den Ersatzweg aus. Wähle unter **Konfigurieren › Was Home Assistant meldet** zum Beispiel schwache Batterien oder einen Wassermelder. Nach einem Neustart wartet Home Assistant drei Minuten, bis die Geräte wieder da sind.

Unter **Einstellungen › Schlüssel** kannst du die Freigaben für jeden Zugang ändern. Home Assistant sieht immer Alarmzahlen, Schweregrad und Systemstatus. Voreingestellt ist außerdem **Eigene Alarme melden und beheben**. Gib Wartung, Stummschalten, Ersatzweg und Pleje nur bei Bedarf frei. Für das Stummschalten kritischer Alarme brauchst du eine zusätzliche Freigabe.

**Alarm** bleibt an, solange ein Problem offen ist, auch während einer Stummschaltung. Kann Vink den Alarmstand nicht bestätigen, sind die Alarmzähler und die zugehörigen Problemsensoren nicht verfügbar. Verwende für eine Entwarnung nur einen bestätigten Alarmstand.

**Ausstehende Meldungen an Vink** zählt auch Änderungen und Entwarnungen. **Letzte Übermittlung erfolgreich** zeigt, ob Vink die letzte Übermittlung angenommen hat. **Ersatzweg eingerichtet** sagt nichts darüber aus, ob ein Handy bereits geklingelt hat.

Verlass dich bei Rauch und Wasser auch auf den Melder selbst.

## Pleje auf demselben Gerät

Mit [Pleje ab 0.5.4](https://github.com/bryggers/pleje-homeassistant) und Vink ab 0.6.5 brauchst du keinen Schlüssel zu kopieren. Der Pleje-Port kann geschlossen bleiben.

1. Öffne in Vink **Profilbild › Apps**. Tippe unter **Gefunden** bei Pleje auf **Verbinden**.
2. Öffne Pleje in der Seitenleiste von Home Assistant.
3. Zeigen beide Apps dieselbe zweistellige Zahl, tippe in Pleje auf **Erlauben**. Die Apps tauschen ihre Schlüssel selbst aus. Hast du die Verbindung nicht angefordert oder weichen die Zahlen ab, tippe auf **Nicht erlauben**.

Fehlt Pleje unter **Gefunden**, öffne **Profilbild › Apps** erneut, sobald beide Apps laufen.

Fragt Vink nach einem Schlüssel, aktualisiere beide Apps. Bleibst du bei einer älteren Fassung, lege in Pleje unter **Profilbild › Verbindungen › Schlüssel** einen eigenen Schlüssel für Vink mit der Berechtigung **alles** an. Kopiere ihn in Vink, lass die gefundene Adresse stehen und tippe auf **Verbinden**.

## HTTPS und Mitteilungen

Der Knopf öffnet Vink im Heimnetz in einem eigenen Tab. Verwendest du Home Assistant von unterwegs, funktioniert die lokale Adresse dort nur über eine Verbindung ins Heimnetz. **Gib Port 3300 nicht im Router frei.**

Für Mitteilungen braucht dein Handy eine eigene HTTPS-Adresse für Vink. Die HTTPS-Adresse von Home Assistant gilt nur für Home Assistant.

1. Richte auf deinem Reverse-Proxy einen Namen mit gültigem Zertifikat ein, etwa `vink.example.org`. Der Name muss im Heimnetz auf den Proxy zeigen. Für ein Zertifikat ohne offenen Router-Port eignet sich die [DNS-Prüfung mit Caddy](https://caddyserver.com/docs/automatic-https#dns-challenge).
2. Leite den Namen an den Rechner mit Home Assistant weiter. Ersetze in diesem Beispiel für Caddy die Adresse und den Namen durch deine eigenen.

   ```
   vink.example.org {
       reverse_proxy 192.168.1.20:3300
   }
   ```

3. Der Proxy muss den Hostnamen erhalten und `X-Forwarded-Proto` und `X-Forwarded-For` setzen. Caddy macht das selbst. Beschränke den Port im Netz möglichst auf den Proxy. Öffne in der App-Konfiguration die ungenutzten optionalen Einstellungen. Trage unter **Feste Adresse von Vink** die Adresse ein, etwa `https://vink.example.org`. Speichere und starte die App neu.
4. Öffne die HTTPS-Adresse am Handy. Auf dem iPhone wähle in Safari **Teilen › Zum Home-Bildschirm** und öffne Vink über das neue Symbol. Schalte in den Einstellungen von Vink **Mitteilungen** ein und tippe auf **Probe senden**.

## Sicherung und Wiederherstellung

Wähle unter **Einstellungen › System › Backups** die App **Vink** mit aus. Die Sicherung enthält die Einstellungen, die Datenbank und die Schlüssel für Mitteilungen. Bewahre die Sicherung verschlüsselt auf und lege den Notfallschlüssel getrennt ab.

Stelle die App über dieselbe Seite wieder her. Wenn sie danach noch gestoppt ist, tippe unter **Info** auf **Starten**. Bei einer Sicherung im laufenden Betrieb lädt Vink zuerst die Datenbank aus der Sicherung. Das kann einige Minuten dauern. Melde dich danach neu an. Prüfe bei einer neuen Adresse auch die Mitteilungen.

## Wenn etwas nicht klappt

- **Die App startet nicht.** Öffne den Reiter **Protokoll**. Prüfe die Angaben unter **Konfiguration**. Ist der Port belegt, wähle unter **Netzwerk** einen freien Port und passe gegebenenfalls das Ziel im Proxy an.
- **Die Seite öffnet sich nicht.** Probiere im Heimnetz die IP-Adresse deines Home-Assistant-Rechners mit Port 3300, etwa `http://192.168.1.20:3300`. Bei einer falschen Weiterleitung leere das Feld **Feste Adresse von Vink** und starte die App neu.
- **Die Wiederherstellung bricht ab.** Prüfe den freien Speicher und versuche es erneut. Bei einer beschädigten Sicherung wähle eine ältere.
