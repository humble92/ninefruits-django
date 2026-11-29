# 28. LMS-Anbindung

Menü: Verwaltungsoberfläche **LMS-Anbindung > LMS-Plattformen**, **Kursverknüpfungen**, **Synchronisationsprotokolle** (Berechtigung `LMS-Plattformen, Verknüpfungen und Synchronisation verwalten`; Standard: Systemadministration, Lehrplanung). Lehrpersonen verwenden die LMS-Links unter **Meine Lehre** im Portal und in den Kursdetails sowie **Punkte aus dem LMS laden** auf dem Bildschirm der Noteneingabe. Das Laden unterliegt denselben Bedingungen wie die Noteneingabe (die zugewiesene Lehrperson, innerhalb des Zeitraums der Noteneingabe).

Details für Entwickler/innen (Schreiben eines Konnektors, die API) stehen im [Leitfaden zur LMS-Anbindung](../../../lms-integration-guide.md).

## Was wohin geht

| SIS → LMS | Wann |
|---|---|
| Kurs (Anlegen des Kurses) + Lehrpersonen | Wenn der Kurs **veröffentlicht** wird, und mit `lms_sync` |
| Bestätigte Belegung → Einschreibung | Sofort bei Belegung, Nachrücken von der Warteliste oder Belegung durch Mitarbeitende |
| Abmeldung oder Rücktritt → Austragung | Sofort |
| Vollständiger Abgleich | Täglich um 02:30 Uhr (`lms_reconcile`, zeitgesteuerte Aufgabe `lms.reconcile`) |

| LMS → SIS | Wann |
|---|---|
| Endpunktzahlen (Entwurf) | Wenn die Lehrperson auf dem Bildschirm der Noteneingabe auf **Punkte aus dem LMS laden** klickt. Speichern und Einreichen übernimmt die Lehrperson |

Endgültige Noten werden nicht an das LMS gesendet. Kursmaterialien, Aufgaben und Quizze liegen im LMS.

## Plattformen

**LMS-Plattformen** haben folgende Felder: Code, Name (je Sprache), Treiber, Basis-URL, Zugangsdaten, Optionen, aktiv, Teilnehmerlisten synchronisieren, Endpunktzahlen abrufen.

| Treiber | Zugangsdaten | Erforderliche Optionen |
|---|---|---|
| **Keiner (nur protokollieren)** | Keine | Keine |
| **Moodle** | `token` (Webservice-Token) | Keine (`category_id` u. a. optional) |
| **Open edX** | `client_id`, `client_secret` | `org`, `studio_url` |
| **D2L Brightspace** | `client_id`, `private_key` (privater RSA-Schlüssel als PEM), optional `key_id` | `course_template_id`, `user_role_id`, `role_instructor`, `role_student` |
| **Blackboard Learn** | `key`, `secret` | Keine (`data_source_id` empfohlen) |
| **Canvas LMS** | `token` (Zugriffstoken eines Administrators) | Keine (`account_id` empfohlen) |

- Treiber **Keiner (nur protokollieren)**: ruft nichts auf und protokolliert, was gesendet würde. Verwenden Sie ihn, um den Ablauf zu prüfen oder für Vorführungen vor der Anbindung. Die Plattform `DEMO` in den Demodaten verwendet ihn.
- Die übrigen Treiber rufen die REST-API des jeweiligen LMS direkt auf. Kurse werden mit dem Code `{Semester}-{Fach}-{Kurs}` angelegt. Benutzer/innen werden zuerst über die E-Mail-Adresse der Hochschule unter den vorhandenen Konten gesucht und nur dann angelegt, wenn keines gefunden wird.
- Was im jeweiligen LMS vorzubereiten ist (Dienstkonto, Berechtigungen, Ausstellen von Tokens), und die vollständige Liste der Optionen stehen in Abschnitt 5 des [Leitfadens zur LMS-Anbindung](../../../lms-integration-guide.md#5-내장-커넥터와-플랫폼별-설정).
- **D2L Brightspace** authentifiziert sich mit einer Signatur über einen privaten Schlüssel. Tragen Sie bei der Registrierung der App in Brightspace als JWKS-URL `https://{Adresse dieses Systems}/lms/{Plattformcode}/jwks.json` ein. Diese Adresse ist erst erreichbar, wenn die Plattform gespeichert wurde.
- Wird **Aktiv** eingeschaltet, fließen Veröffentlichungen von Kursen und Belegungsänderungen ab dann sofort, und die Plattform wird in den nächtlichen Abgleich einbezogen. Probieren Sie vor dem Einschalten **Erneut synchronisieren** mit einem einzelnen Kurs auf einer Testinstanz aus.
- **Zugangsdaten** werden als ein `key=value` pro Zeile geschrieben (z. B. `token=...`). Sie werden verschlüsselt gespeichert und nie wieder angezeigt. Bleibt das Feld beim Bearbeiten leer, bleiben die gespeicherten Werte erhalten. Auch der Verlauf der Datenänderungen enthält die Werte nicht.
  - Mehrzeilige Werte wie der `private_key` (PEM) von D2L werden in einer Zeile eingefügt (`private_key=-----BEGIN PRIVATE KEY----- MIIE... -----END PRIVATE KEY-----`). Das System stellt die Zeilenumbrüche wieder her.
- **Optionen** werden ebenfalls als ein `key=value` pro Zeile geschrieben (z. B. `role_student=110`). Sie sind nicht geheim und werden daher auf dem Bearbeitungsbildschirm wieder angezeigt. Ja/Nein-Werte schreiben Sie als `true`/`false`.

## Kursverknüpfungen und Synchronisationsprotokolle

- **Kursverknüpfungen**: welcher Kurs mit welchem Kurs der Plattform verknüpft ist (ID, URL), Status (Ausstehend/Verknüpft/Fehlgeschlagen), letzte Synchronisation und Fehler. Filter für Plattform, Status und Semester; Suche nach Code der Lehrveranstaltung. Die Zeilenaktion **Erneut synchronisieren** (mit Bestätigungsseite) überträgt Kurs, Lehrpersonen und Teilnehmerliste erneut.
- **Synchronisationsprotokolle**: Ergebnis und Meldung pro Schritt (Kurs, Mitglied hinzufügen und entfernen, Punkte abrufen, Punkte übermittelt, Abgleich). Hier finden Sie die Ursache eines Fehlers. Das Öffnen einer Zeile zeigt Start- und Endzeit sowie den Inhalt (Payload).
- Befehle: `uv run manage.py lms_sync {platform} --term={term}` (vollständige Übertragung, `--dry-run`), `uv run manage.py lms_reconcile` (Abgleich). Siehe [Betriebsbefehle](../operations/commands.md#lms-anbindung-phase-12).

## Portal

- Der Link zum Kurs auf der Plattform wird in den Kursdetails für Studierende und Lehrpersonen sowie in der Liste **Meine Lehre** der Lehrperson angezeigt (Spalte **LMS**; nur verknüpfte Kurse).
- Noteneingabe: Wenn bei der Plattform **Endpunktzahlen abrufen** eingeschaltet und der Kurs verknüpft ist, erscheint die Schaltfläche **Punkte aus dem LMS laden**. Sie füllt nur die Punktespalte und speichert nicht.

## Integrations-API

Eine API (`/api/v1/lms/platforms/...`) dient Plattformen, die Ergebnisse später melden oder ihre Punkte selbst senden. Legen Sie ein eigenes Integrationskonto an, das nur die Berechtigung `LMS-Plattformen, Verknüpfungen und Synchronisation verwalten` hat; der Betrieb stellt sein Token mit `uv run manage.py api_issue_token {email} --days=365` aus und übergibt es der Administration der Plattform. Das Token wird nur einmal angezeigt, bei der Ausstellung. `api_revoke_tokens` widerruft es. Ausstellen und Widerrufen werden im Protokoll erfasst.

- Über die Punkteübermittlung (`.../scores/`) empfangene Punkte werden ebenfalls nicht gespeichert. Klickt die Lehrperson auf **Punkte aus dem LMS laden**, füllen die zuletzt empfangenen Punkte das Formular als Entwurf.
- Synchronisationsergebnisse (`.../sync-results/`) werden in den **Synchronisationsprotokolle** aufbewahrt, und Ergebnisse zu Kursen ändern den Status in **Kursverknüpfungen**.

## Häufige Fragen

- **Ein/e Studierende/r fehlt im LMS.** Für die Synchronisation braucht die Person ein Konto (Benutzer). Fehlt es, laden Sie sie ein ([Kapitel 14](14-merge-and-invitations.md)); der nächste Abgleich fügt sie hinzu.
- **Eine Synchronisation bleibt fehlgeschlagen.** Lesen Sie die Meldung im Synchronisationsprotokoll.
  - Bei `Credential [...] is missing` oder `Option [...] is missing` tragen Sie die betreffenden Zugangsdaten bzw. die Option ein.
  - Bei `HTTP 401` oder `403` ist das Token abgelaufen oder es fehlen Berechtigungen.
  - Klicken Sie nach dem Korrigieren der Werte auf **Erneut synchronisieren**.
- **Die Belegung eines Studierenden wurde storniert, er ist aber noch in Canvas.** Canvas „beendet“ (conclude) die Einschreibung standardmäßig und behält die Punkte. Beendete Studierende verschwinden aus der Teilnehmerliste des Kurses. Um die Einschreibung ganz zu löschen, verwenden Sie die Option `unenroll_task=delete`.
- **Wir haben die Plattform gewechselt.** Legen Sie die neue Plattform an und schalten Sie bei der alten Aktiv aus. Verknüpfungen werden pro Plattform getrennt angelegt.

## Bildschirme in dieser Installation

Die Bildschirme und Funktionen sind die des Originals (Filament, Livewire); einige Abläufe unterscheiden sich.

- Zugangsdaten werden als `key=value`-Zeilen in ein Textfeld eingegeben statt in die Schlüssel/Wert-Tabelle des Originals. Fehlerhafte Zeilen werden mit ihrer Zeilennummer abgelehnt.
- Auch Optionen werden als `key=value`-Zeilen in ein Textfeld eingegeben statt in die Schlüssel/Wert-Tabelle des Originals.
- **Erneut synchronisieren** führt über eine Bestätigungsseite. Fehler des Konnektors (fehlende Einstellungen, ein Ausfall der Plattform) erscheinen als Meldung „Synchronisation fehlgeschlagen: ...“, und die Kursverknüpfung wird Fehlgeschlagen (das Original zeigte eine Fehlerseite).
- Synchronisationsprotokolle sind schreibgeschützt. Das Öffnen einer Zeile zeigt den Inhalt als JSON.
- **Punkte aus dem LMS laden** auf dem Bildschirm der Noteneingabe steht in der Schaltflächenzeile unter der Tabelle. Die Seite wird erneut angezeigt, wobei nur die Punktefelder geändert sind und bereits Eingegebenes erhalten bleibt. Nichts wird gespeichert, bis Sie auf **Entwurf speichern** klicken.
- Die Integrations-API und die Token-Befehle (`api_issue_token`, `api_revoke_tokens`) sind in dieser Installation neu (das Original hatte keine API).

[Inhalt des Administrationshandbuchs](README.md)
