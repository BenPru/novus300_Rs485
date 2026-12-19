# Neue Hardware mit Integrations-Diagnosedaten melden

[English](DIAGNOSTICS.md)

<a id="xor-beta-20261123b1"></a>
<a id="xor-beta-20261124b1"></a>
<a id="xor-beta-20261128b1"></a>
<a id="xor-beta-20261128b2"></a>
<a id="xor-beta-20261130b1"></a>

<a id="xor-profile"></a>

## Novus der ersten Generation (XOR-Bus)

Anlagen bis Seriennummer 14999 nutzen den Bus mit XOR-Prüfsumme. Was das Profil
**XOR** liest, die Panelerkennung und der **Schreibzugang über EWT-Klappe (Beta,
TFT-Panel)** stehen in der
[README](../README.de.md#novus-der-ersten-generation-xor-bus).

Die zurückgezogene **2026.11.28b2** antwortete auf die Abfrage des Masters als
Panel (`02`), während das echte Panel ebenfalls antwortete; die Antworten
kollidierten, und die Anlage zeigte einen Fan-Slave-Kommunikationsfehler, der
nur durch Netztrennung verschwand. Schreiben auf XOR antwortet jetzt nur als
EWT-Klappe (`07`) und ist standardmäßig aus. Ab 2026.11.30b1 wird ohne diese
Option nie geschrieben.

### Installieren und Profil wählen

1. Home Assistant und die vorhandenen Integrationsdateien sichern.
2. Die Integrationsversion über HACS installieren und **Home Assistant** neu
   starten, nicht die Lüftungsanlage.
3. **Einstellungen > Geräte & Dienste > Paul Novus 300 RS-485 Bus >
   Konfigurieren > Allgemein und Anlageneinstellungen** öffnen und
   **Hardware-/Firmwareprofil > XOR** wählen. Speichern. Dieselbe Auswahl gibt es
   unter **Neu konfigurieren > Schnittstelle: RS-485-Bus** und bei der
   Einrichtung. Ein Profilwechsel speichert nur die Auswahl, ignoriert andere
   Änderungen im selben Formular und lädt die Integration neu.
4. **9600, 8N1** verwenden; mit Netzwerkkonverter TCP-Server und Transfer
   Protocol None (REAL_COM wird erkannt, sperrt aber das Schreiben). Die Option
   für dynamische Adressen gilt nur für CRC16. Auf einer XOR-Anlage nicht CRC16
   wählen.

Das Panel (LED oder TFT) wird innerhalb von Sekunden erkannt und gespeichert
(Diagnose: `protocol.panel`, `panel_reason`, `panel_evidence`); die Integration
lädt dann einmal mit den Entitäten für dieses Panel neu.

### Aufzeichnen, ohne Befehle zu senden

Auf der **Geräteseite** unter **Diagnose** einmal **120 Sekunden passiv
aufzeichnen** drücken. Genutzt wird ausschließlich die bestehende
Empfangsverbindung; **keine Befehle**, auch kein Register-Dump.
Mindestens 125 Sekunden warten und dann die Integrationsdiagnose wie unten
beschrieben herunterladen. Eine laufende Aufzeichnung wird nicht überschrieben;
nach dem Download lässt sich eine neue starten.

`passive_recording` enthält UTC-Zeiten, vollständige Byte-Reihenfolge, Bytezahl
und Status (`recording`, `complete`, `truncated`; anfangs `not_started`).
Kleine Lesevorgänge werden in ungefähr 100-ms-Blöcken zusammengefasst;
deren Zeitstempel bezeichnet den ersten Lesevorgang, nicht jedes einzelne Byte.
Grenzen: 120 Sekunden, 1 MiB oder 2400 Blöcke. `complete` mit null Bytes bedeutet
keinen Empfang, **keinen** Kommunikationserfolg. Die Daten bleiben bis zum
Ersetzen/Neuladen im Arbeitsspeicher; vor HA-Neustart oder Reload herunterladen.

Zuerst unverändert aufzeichnen. Für LED-Paneltests die Abläufe unten verwenden.
Genaue Aktionszeiten mit UTC-Abweichung, LED-Anzahl und HA-Stufe notieren;
das LED-Panel hat keine Temperatur- oder Uhranzeige.
Anlagen-, Panel-, Hardware- und Software-/BUS-Version von zugänglichen Infoseiten
oder Typenschildern ablesen; Fotos mit geschwärzten Seriennummern helfen.
Keine geöffneten spannungsführenden Abdeckungen, Frost-/Heizungsänderungen,
Resets, Lüftungsneustarts oder Dumps. **Vor Upload Datenschutz prüfen:** Abschnitt 4.

### Alle sieben LED-Stufen prüfen

Nur am physischen Panel und mit im normalen Betrieb passenden Stufen testen.
Soweit sinnvoll auf Stufe 1 beginnen. Passive Aufzeichnung starten, nach 20 s
Stufe 2, nach 50 s Stufe 3 und nach 80 s wieder die ursprüngliche normale Stufe
wählen. Tatsächliche Tastendrücke, LED-Anzahl und anschließend eingependelte
HA-Anzeige notieren. Nach 125 s Diagnose herunterladen, **bevor** die nächste
Aufzeichnung gestartet wird.

Sofern höhere Stufen im normalen Betrieb passen, separat aufzeichnen:
nach 20 s Stufe 4, nach 40 s Stufe 5, nach 60 s Stufe 6, nach 80 s Stufe 7,
nach 100 s die ursprüngliche normale Stufe wiederherstellen.
Bei mehreren +/-Tastendrücken auch Zwischenstufen notieren. Keine ungewöhnlich
hohen Stufen nur für den Test wählen. Bei falscher HA-Anzeige denselben
Rohmitschnitt anhängen; er enthält die zur Korrektur benötigten Bytes.
Dateien etwa `stages-1-3.json` und `stages-4-7.json` nennen.

Je Aktion: `lokale Uhrzeit mit UTC-Abweichung | Taste/Anzahl Tastendrücke |
LED-Anzahl | HA-Stufe | raw_value | mapping_status`.
Aktive Automationen, Stoßlüftung und mögliche externe Übersteuerung nennen,
aber Automationen oder Verkabelung nicht eigens für die Aufnahme ändern.

### Passive Dumps der anderen LED-Tasten

Das sind **reine Empfangsmitschnitte**, keine aktiven Register-Dump-Anfragen.
Pro Funktion eine separate 120-s-Aufzeichnung, Download nach 125 s.
Anfangsstufe, Modus-LEDs und genaue Aktionszeit notieren. Die physische Taste
etwa nach 20 s betätigen und danach alle LEDs sowie die HA-Stufe beobachten.
Den ursprünglichen Modus nur auf bekanntem normalem Bedienweg zurückstellen;
Zeitpunkt und Bedienung notieren. Im Zweifel die nächste reguläre Nutzung
aufzeichnen, statt einen Test zu erzwingen.

| Taste | Bedeutung laut Novus-Anleitung | Sinnvolle Aufnahme |
|---|---|---|
| + / - | Sieben gewählte Lüfterstufen | Stufentests oben |
| Stoßlüftung | Zeitprogramm auf Stufe 7, Werkseinstellung 15 Minuten | `boost.json`: Aktivierung bei normaler Nutzung; Stoßlüftungs-LED von Stufen-LEDs unterscheiden |
| Zu- und Abluft | Betrieb beider Lüfter | `balanced.json`, gegebenenfalls Rückkehr aus anderem erlaubtem Modus |
| Nur Abluft | Zuluftlüfter abgeschaltet | `extract-only.json`, **nur wenn diese Betriebsart zulässig ist** |
| Nur Zuluft | Abluftlüfter abgeschaltet | `supply-only.json`, **nur wenn zulässig** |
| Filter/Reset | Filterlaufzeitzähler zurücksetzen | `filter-reset.json`, **nur bei tatsächlich fälliger Filterwartung**, nicht eigens zur Diagnose |

**Feuerstättenwarnung:** Laut Anleitung muss der Abluft-Modus beim Betrieb mit
Feuerstätte gesperrt sein. Nicht entsperren, Verriegelungen umgehen oder
Einlüfterbetrieb ohne geklärte Zulässigkeit testen. Keine versteckten
Kombinationen für Feuerstätte, Bypassschwellen oder Disbalance ausprobieren.
Standby, Netzneustart, Frost-/Heizungsänderungen und aktive Dumps sind nicht nötig.
Das reguläre Ende der Stoßlüftung bei Bedarf separat erfassen; die zweiminütige
Aufzeichnung reicht nicht über die werkseitigen 15 Minuten.
Die manuellen Stoßlüftungs-/Luftartaufnahmen vom 26. November müssen nicht
wiederholt werden. Zuerst den neuen Sensor bei normaler Nutzung mit den LEDs
vergleichen. Optional die passive 120-s-Aufnahme kurz vor dem erwarteten
natürlichen Ende starten, LED-Wechselzeit notieren und nach Abschluss
herunterladen. Dauer nicht ändern, nichts zurücksetzen und keine Einlüftertests
eigens dafür wiederholen.

Diagnosedaten einer anderen kompatiblen Lüftungsanlage oder zusätzlicher
Ausstattung (zum Beispiel einer EWT-Klappe) helfen, unbekannte Busregister
zuzuordnen. Eine Meldung bedeutet noch nicht, dass die Hardware unterstützt
wird. Die bestehende Integrationsverbindung genügt: kein zusätzlicher
TCP-Client, keine Änderungen an der Busverkabelung und kein separates
Aufzeichnungsprogramm.

## 1. Hardware beschreiben

Genauen Anlagentyp, Panelmodell und Firmwareversionen notieren, soweit bekannt.
Home-Assistant- und Integrationsversion sowie Verbindungstyp und gegebenenfalls
Bridge-Version ergänzen.

Die **tatsächlich verbaute** Ausstattung auflisten, etwa Bypass, EWT-Klappe,
Defroster, Sole-Defroster und Nachheizung, möglichst mit Typ/Modell.
Davon getrennt angeben, welche Ausstattung Panel und Integration melden.
Installationsflags nicht zum Abgleichen verändern. Fehlende oder unerwartete
Werte und die tatsächlich am Panel angezeigten Werte beschreiben.

## 2. Ausgangszustand und einzelne Aktionen aufnehmen

1. Bei verbundener Integration und eingehenden Daten eine Ausgangsdiagnose wie
   unten beschrieben herunterladen.
2. Datum und genaue lokale Uhrzeit **mit Zeitzone/UTC-Abweichung**, aktuellen
   Modus und ursprünglichen Wert der betrachteten Einstellung notieren.
3. Soweit gefahrlos möglich, das betreffende vorhandene Panelmenü öffnen, ohne
   Änderungen zu speichern. Zeitpunkt und angezeigte Werte notieren und sofort
   Diagnosedaten herunterladen. Manche Werte werden erst beim Speichern oder
   Anlagenstart gesendet; bloßes Öffnen muss sie nicht sichtbar machen.
4. Nur wenn im normalen Betrieb vertretbar, **eine bekannte, unkritische
   Einstellung** am physischen Panel ändern. Aktion, Zeitpunkt sowie Vorher-/
   Nachher-Wert protokollieren und sofort Diagnosedaten herunterladen.
   Panelbedienung klar von HA-Bedienung und Automationen unterscheiden.
5. Geänderte Einstellung auf den Originalwert zurückstellen, am Panel prüfen,
   Zeitpunkt notieren und erneut Diagnosedaten herunterladen. Jede Datei
   eindeutig benennen und der jeweiligen Aktion zuordnen.

Auch eine rein passive Meldung ohne Änderungen ist hilfreich. Frostschutz,
Heizungstypen, Installationsflags und unbekannte Serviceparameter nicht für
eine Aufzeichnung verändern. Die Anlage nicht nur für fehlende Register neu
starten. Zwischen Aktion und Download weder HA neu starten noch die Integration
neu laden.

Beispiel für das Aktionsprotokoll (eigene Daten, Zeiten und Werte einsetzen):

| Zeitpunkt mit UTC-Abweichung | Aktion und Bedienort | Vorher | Nachher | Datei |
|---|---|---|---|---|
| JJJJ-MM-TT 14:01:00+01:00 | Ausgangsdiagnose, keine Änderungen | ... | Unverändert | baseline.json |
| JJJJ-MM-TT 14:02:10+01:00 | EWT-Menü am Panel geöffnet, nicht gespeichert | Panel zeigt ... | Unverändert | ewt-menu.json |

Bei Lüfterstufen **Wechsel auf eine andere Stufe** und **erneutes Drücken der
bereits aktiven Stufe** unterscheiden. Panel-Stufe, HA-Prozentwert,
ursprünglichen Stufen-Prozentwert und aktive Automationen notieren.
Ein wiederholter Buswert allein belegt keinen Tastendruck.

## 3. Integrations-Diagnosedaten herunterladen

In Home Assistant **Einstellungen > Geräte & Dienste > Integrationen** öffnen,
**Paul Novus 300 RS-485 Bus** aufrufen und beim betreffenden Integrationseintrag
im Drei-Punkte-Menü **Diagnosedaten herunterladen** wählen. Je nach
Frontendversion zuerst die Integrationsdetails öffnen, um das Eintragsmenü zu
erreichen.

Die JSON-Datei enthält ausgewertete Werte, den bekannten Parameterblock,
Meldungs-/Statushistorie und `raw_bus_log.chunks`. Das Rohprotokoll bewahrt die
empfangenen Bytes **vor der Auswertung** auf, also auch noch unbekannte Werte.
Jeder Chunk enthält `time` in UTC und die Bytes als Hexadezimaltext in `hex`.

Der Rohpuffer umfasst die letzten **3000 empfangenen Chunks im Arbeitsspeicher**,
keine feste Minutenzahl. Ein Chunk ist ein serieller Leseblock, nicht zwingend
ein vollständiges Telegramm. Alte Chunks werden überschrieben; Neustart oder
Neuladen der Integration leert den Puffer. Deshalb nach jeder Aktion zeitnah
herunterladen. Ein leerer Puffer oder fehlender Wert beweist nicht, dass die
Hardware diesen Wert nicht besitzt.

## 4. Datenschutz vor dem Hochladen prüfen

**Die Integration anonymisiert ihre Diagnosedaten derzeit nicht.** Enthalten
sind Konfiguration/Optionen, interne Adressen oder Hostnamen und
Gerätekennungen. Auch die Rohbytes können Kennungen enthalten. Der
Diagnoserahmen von Home Assistant kann weitere Systeminformationen enthalten.

Vor öffentlichem Hochladen eine **Kopie** jeder Datei prüfen. Zugangsdaten,
Tokens, persönliche Angaben und identifizierende Adressen/Seriennummern überall
entfernen, bei Bedarf auch aus Rohdaten. Zeitstempel, Firmwareversionen und
relevante Registerbytes möglichst erhalten und entfernte Bereiche im Issue
benennen. Wenn sich eine Datei nicht sicher bereinigen lässt, nicht öffentlich
hochladen. Niemals `.storage/auth`, `secrets.yaml` oder ein komplettes
Home-Assistant-Backup anhängen.

## 5. GitHub-Issue anlegen

Das [Issue-Formular „New hardware / diagnostic data“](https://github.com/BenPru/novus300_Rs485/issues/new?template=new-hardware.yml)
öffnen. Deutsch oder Englisch ist möglich.

Hardware/Versionen, tatsächlich verbaute Ausstattung, fehlende oder unbekannte
Werte und das Aktionsprotokoll eintragen. Die geprüften Diagnose-JSON-Dateien
per Drag-and-drop im Diagnosefeld anhängen und den Upload abwarten; alternativ
als ZIP. Nicht Tausende Rohprotokollzeilen in den Text kopieren.

Vorschau und Anhänge vor dem Absenden prüfen. Die Daten ermöglichen Vergleiche
bekannter und unbekannter Register, belegen allein aber weder einen sicheren
Schreibbefehl noch den physischen Absender eines Telegramms.
