# Phasenumschaltung für Heidelberg Energy Control

> **Hinweis:** Dies ist ein Fork von [zivillian/heidelberg-1p3p](https://github.com/zivillian/heidelberg-1p3p).
> Idee, Hardware-Aufbau und die Projektbeschreibung unten stammen von dort.
> Unterschiede in diesem Fork:
> - Firmware komplett auf **natives ESP-IDF** (5.5.6) umgestellt, ohne Arduino/PlatformIO
> - **LAN (Ethernet)** auf dem Dingtian DT-R002 funktioniert, mit automatischem Wechsel auf WLAN bei Ausfall
> - Update per **OTA**, Releases mit Versionsnummer, [Fehlercodes](#fehlercodes) für Sicherheitsabschaltungen
> - **Experimentell:** Unterstützung für die **ABL eMH1** (siehe [ABL eMH1](#abl-emh1-experimentell))
> - Unterstützt wird nur das **Dingtian DT-R002** (ESP32 mit Relais, RS485 und LAN); die Firmware wird nur für dieses Board gebaut und getestet
>
> Für die Phasenumschaltung braucht evcc weiterhin einen Patch, in das offizielle evcc wird er voraussichtlich nicht übernommen: [modifizierte evcc Version](https://github.com/jetronic18s/evcc/tree/1p3p-0.321.0), Branch `1p3p-0.321.0` (Heidelberg und ABL eMH1). Das ist evcc 0.321.0 mit dem Patch von [zivillian](https://github.com/zivillian/evcc) und zusätzlich dem Auslesen der Phasen vom ESP32 ([PR an zivillian](https://github.com/zivillian/evcc/pull/1)).

## Warum?

Die Wallbox unterstützt von Hause aus keine automatische Umschaltung zwischen 1 und 3-Phasen Betrieb. Dabei kann die Wallbox sowohl 1 als auch 3-phasig angeschlossen werden. Um den Ertrag bei PV Überschussladen zu steigern, kann es insbesondere im Winter oder der Übergansgzeit hilfreich sein die Anzahl der Phasen je nach verfügbarer Leistung umzuschalten.

Viele behelfen sich mit einem Lasttrennschalter und schalten manuell um, aber da [evcc](https://evcc.io/) die automatische Umschaltung unterstützt wollte ich das auch für meine Wallbox nachrüsten.

## Wie?

Zwischen die Sicherung und die Wallbox kommt ein Kasten mit 2 Schützen, und eine Platine mit einem ESP32, RS485-TTL Adapter und zwei Relais. EVCC spricht mit dem Mikrocontroller ModbusTCP und erreicht darüber auch die Wallbox. Über ein zusätzliches Register [könnte EVCC die Anzahl der genutzten Phasen auslesen und setzen](https://github.com/evcc-io/evcc/discussions/6168#discussioncomment-4925261).

Beim Umschalten wird durch den ESP zuerst die Ladeleistung auf 0 reduziert und darauf gewartet, dass das Fahrzeug nicht mehr lädt. Anschließend wird die Wallbox komplett vom Strom getrennt und nach einer Pause von 2 Sekunden mit der gewünschten Phasenkonfiguration neu gestartet. Aus Sicht des Fahrzeugs gab es einen kurzen Stromausfall. Dadurch, dass die Ladeleistung vorher auf 0 reduziert wurde, wird nicht unter Last geschaltet.

## Funktioniert das wirklich?

Ich habe meinen Prototyp gebaut und mit meiner Wallbox getestet - das sieht sehr gut aus. Die Kommunikation zwischen EVCC und der Wallbox über den ESP funktioniert einwandfrei. Die manuelle Umschaltung über das Webinterface des ESP und über ein Modbus Register funktioniert mit und ohne Auto. Auch die Umschaltung über das evcc Webinterface und die automatische Umschaltung abhängig vom Überschuss funktioniert ([mit der modifizierten evcc Version](https://github.com/zivillian/evcc)) problemlos.

## Ethernet (Dingtian DT-R002)

Der Dingtian DT-R002 (DEV) hat einen JL1101 PHY (RTL8201F kompatibel) und einen RMII Anschluss. In diesem Projekt ist Ethernet für das Board integriert. Pins:

- RMII_CLK: `GPIO17`
- MDC: `GPIO23`
- MDIO: `GPIO18`
- PHY RST/PWR: `GPIO0`

## Firmware installieren

Fertige Firmware gibt es unter [Releases](https://github.com/jetronic18s/heidelberg-1p3p/releases):

- **Update per OTA:** Weboberfläche → *Firmware update* → `heidelberg-1p3p-<version>.bin` hochladen. Der ESP stoppt vorher das Laden und sperrt die Wallbox, evcc nimmt das Laden danach wieder auf (im PV-Modus erst nach der eingestellten Einschaltverzögerung).
- **Erstinstallation per USB-Seriell:** Flash-Bundle (ZIP) aus dem Release verwenden, Anleitung liegt als `README.txt` bei. Das Pinout zum Flashen: [Link](docs/Dingtian%20Relay%20Board%20ESP32%20Flash%20Pinout.jpg)
- **Umstieg von zivillians Version** (Arduino, z. B. 0.0.2): Die Partitionstabelle ist anders, ein OTA-Update geht deshalb nicht. Einmal per USB-Seriell den Flash komplett löschen (`python3 -m esptool --port /dev/ttyUSB0 --chip esp32 erase-flash`) und dann das Flash-Bundle flashen. Danach sind keine Einstellungen mehr gespeichert: Ohne LAN startet das WLAN-Konfigurationsportal unter `http://192.168.4.1`, mit LAN ist die Weboberfläche unter der per DHCP vergebenen Adresse erreichbar. WLAN und Einstellungen dort neu einrichten. Alle weiteren Updates gehen per OTA.
- **Alte Partitionstabelle mit 1-MB-Slots:** Zeigt die Statusseite unter `Firmware slots` `1024 kB` (z. B. nach einem frühen Testbundle), passt Firmware ab v1.2.0 (über 1 MB) nicht mehr per OTA. Das Update wird dann abgelehnt (ab v1.1.4 mit `OTA image too large`, ältere Versionen melden einen Schreibfehler), die laufende Firmware bleibt aktiv. Abhilfe wie beim Umstieg: einmal den Flash löschen und das Flash-Bundle flashen. Die Zeile `Firmware slots` gibt es erst ab v1.1.4; im Zweifel erst per OTA auf v1.1.4 gehen (passt noch in 1 MB) und nachsehen, oder gleich das Bundle flashen.
- **esptool v4** schreibt Befehle und Optionen mit Unterstrich: `erase_flash`, `write_flash`, `--flash_mode` usw. Die `README.txt` im Bundle enthält beide Varianten.

Die installierte Version steht unten auf der Statusseite (`Version`).

Selbst bauen, Versionierung, Release-Ablauf und Tests: siehe [README_IDF.md](README_IDF.md).

## Bedienung

### Statusanzeige

Unter **Status** werden die Ethernet MAC und IP angezeigt (zusätzlich zu WiFi). Wenn WLAN oder LAN nicht aktiv sind, werden deren IP‑Felder leer gelassen. Zusätzlich wird angezeigt, ob WLAN‑Credentials gesetzt sind.

Die Statusseite ist in Abschnitte gegliedert:

| Abschnitt | Inhalt |
| --------- | ------ |
| Phase switch | Zustand, Safety Fault, Umschaltungen, Relais und Rückmeldungen der Schütze, Schaltspiele |
| evcc (Modbus TCP) | letzte Anfrage von evcc, Watchdog-Timeouts, IP des verbundenen evcc, Bridge-Zähler |
| Wallbox (RS485) | Verbindung zur Wallbox, Ausfälle, Wallbox-Daten, RTU-Zähler |
| Wallbox values | Messwerte der Wallbox: Status, Ströme, Spannungen, Leistung, Energie, Temperatur |
| Wallbox settings | Watchdog-Zeit, Failsafe-Strom, Ladestrom, Fernsperre, Standby |
| Network | LAN, WLAN, Telnet-Debug |
| System | Uhrzeit, Version, Build-Zeit, Laufzeit, Grund des letzten Neustarts, Firmware-Slots, Speicher |
| Events | Ereignisprotokoll, neueste Einträge oben (siehe unten) |

Für die Fehlersuche besonders nützlich:

| Zeile | Beispiel | Bedeutung |
| ----- | -------- | --------- |
| `Phase switches` | `12 since power-on, last 1p to 3p 14 min ago, took 36 s` | Umschaltungen seit dem letzten Einschalten (zählt über Neustarts und OTA-Updates hinweg); zeigt, ob evcc ständig umschaltet. Eine gemerkte Anforderung erscheint als `pending: 3p` |
| `Contactors` | `1p relay on / feedback on, 3p relay off / feedback off` | Sollzustand der Relais und Rückmeldung der Hilfskontakte; passen sie nicht zusammen, stimmt etwas mit Schütz oder Verdrahtung nicht |
| `Contactor cycles` | `1p 412x on, 3p 405x on, 790 phase switches (since v1.2.0)` | Einschaltungen je Schütz und Umschaltungen insgesamt, bleiben auch über einen Stromausfall erhalten (Verschleiß der Schütze). Gezählt wird ab v1.2.0; mit Startwerten (siehe Config) steht dort `(incl. start values)` |
| `evcc` | `last request 2.8 s ago, 0 timeouts since power-on` | letzte Anfrage von evcc und wie oft der Watchdog den Failsafe-Strom gesetzt hat |
| `evcc client` | `192.168.178.9, 1 connected` | wer zuletzt verbunden war: so fällt eine zweite evcc-Instanz auf |
| `Wallbox` | `ok, last answer 0.5 s ago, 0/110 errors (last minute)` | Verbindung zur Wallbox: letzte Antwort, Fehler in der letzten Minute. Im Fehlerfall `not responding for 75 s (timeout)` |
| `Wallbox history` | `1x not responding since power-on, last 3.5 h ago for 75 s; last error: timeout 2 min ago` | Ausfälle seit dem letzten Einschalten und der letzte Fehler. Ein `timeout` deutet eher auf Kabel oder ausgeschaltete Box hin, `CRC error` oder `invalid response` eher auf Störungen |
| `Wallbox info` | `hardware current 6-16 A, software revision 105` | Drehschalter-Einstellung (Register 100/101) und Software-Revision der Wallbox (Register 203) |
| `Last restart` | `brownout (supply voltage dropped)` | Grund des letzten Neustarts des ESP. `brownout` oder `crash` deuten auf Störungen der Versorgung hin, z. B. durch ein brummendes Schütz |
| `Firmware slots` | `app0 1280 kB (running), app1 1280 kB` | die beiden Speicherplätze für die Firmware. Zeigen sie `1024 kB` (alte Partitionstabelle), passen neuere Versionen nicht mehr per OTA: einmal per USB-Seriell den Flash löschen und das Flash-Bundle flashen |
| `Memory` | `145 kB free, minimum 143 kB` | freier Speicher; sinkt das Minimum über Wochen stetig, verliert die Firmware Speicher |

#### Ereignisprotokoll

Der Abschnitt **Events** listet die letzten 100 Ereignisse, z. B.:

```
10.11.2026 16:13:34   phase switch 1p to 3p (evcc), took 37.0 s
10.11.2026 16:10:14   charging stopped, 3.2 kWh
10.11.2026 16:04:44   evcc back after 16.3 s
10.11.2026 16:04:28   evcc timeout, failsafe current 0.0 A
10.11.2026 15:58:35   start: software (reboot, OTA)
10.11.2026 15:58:35   restart requested on the web page
```

Protokolliert werden Starts mit dem Grund, Neustarts (Webseite, Firmware-Update, WLAN-Einstellungen), Umschaltungen mit Auslöser (evcc oder Webseite) und Dauer, aufgegebene Umschaltungen (die Wallbox antwortet 60 s lang nicht, bevor geschaltet wurde), Auto angesteckt/abgesteckt, Laden gestartet/beendet mit der geladenen Energie, Ladepausen (das Auto wartet bei 0 A auf Strom, Status C1, z. B. wenn evcc mangels PV pausiert) und das Fortsetzen, evcc-Timeouts und Wallbox-Aussetzer mit ihrer Dauer, Safety Faults und abgewiesene Modbus-Verbindungen. Die Energie beim Ladeende gilt für die ganze Ladung, Pausen eingeschlossen. Pausiert das Laden in den ersten 90 s nach einer Umschaltung oder einem Start, zählt das weder als Pause noch als Ladeende.

Das Protokoll übersteht Neustarts, OTA-Updates und Abstürze, ein Stromausfall löscht es. Mit **Clear event log** unter dem Protokoll lässt es sich von Hand leeren (mit Rückfrage), etwa nach der Inbetriebnahme; danach steht dort als erster Eintrag `event log cleared on the web page`. Die Schaltspiel-Zähler bleiben dabei bewusst erhalten. Die Uhrzeit kommt per NTP (siehe Config); solange sie nicht gesetzt ist, steht dort die Zeit seit dem Start, z. B. `start 3 + 00:12:05`.

### DHCP vs. statische IP

Unter **Config** kann zwischen DHCP und statischer IP gewechselt werden – sowohl für Ethernet als auch für WiFi. Für statische IP bitte `IP`, `Gateway`, `Netmask` und `DNS` eintragen. (WiFi-Änderungen werden nach einem Reboot zuverlässig aktiv.)

### Zeitserver (NTP)

Unter **Config** kann der NTP-Server eingestellt werden (Hostname oder IPv4-Adresse), Vorgabe ist `pool.ntp.org`; ein leeres Feld setzt wieder die Vorgabe. Bei statischer IP muss ein DNS-Server eingetragen sein, sonst lässt sich `pool.ntp.org` nicht auflösen; alternativ einen NTP-Server per IP-Adresse eintragen. Die Uhrzeit (deutsche Zeit mit Sommerzeit) steht unter **System** auf der Statusseite.

### Schaltspiele nachtragen

Die Schaltspiel-Zähler gibt es erst ab v1.2.0. Hat die Box vorher schon geschaltet, lassen sich unter **Config** im Abschnitt *Contactor cycles: start values* Startwerte eintragen (z. B. geschätzt): Einschaltungen des 1p- und des 3p-Schützes und Umschaltungen, je 0–10.000.000. Die Statusseite zeigt dann Zähler plus Startwert mit dem Zusatz `(incl. start values)`; die Zähler selbst bleiben unverändert. Jede Änderung landet im Ereignisprotokoll (`start value set on the web page: …`). Bei der ABL eMH1 (Variante B) zählt K1 als 3p-Schütz. Startwerte und Zähler überstehen OTA-Updates und einen Flash ohne Löschen; erst ein Löschen des Flash setzt beide auf 0.

### Hostname

Unter **Config** kann ein Hostname gesetzt werden. Dieser wird sowohl für WLAN als auch für Ethernet verwendet.

### WLAN-Zugangsdaten löschen

Unter **WiFi setup** löscht **Delete WiFi credentials** (mit Rückfrage) nur die gespeicherten WLAN-Zugangsdaten (SSID und Passwort) und startet neu. Einstellungen, Schaltspiel-Zähler und Ereignisprotokoll bleiben erhalten. Danach ist das Board über LAN erreichbar oder, ohne LAN, über seinen Setup-Access-Point `<hostname>-setup` unter `http://192.168.4.1`.

### WLAN bei aktivem LAN

Wenn Ethernet Link + IP hat, wird WLAN automatisch deaktiviert. Fällt Ethernet weg, wird WLAN wieder aktiviert.
Wenn kein WLAN eingerichtet ist und LAN wegfällt, startet direkt das WLAN‑Konfigurationsportal unter `http://192.168.4.1`.
Nach erfolgreichem Speichern der WLAN‑Daten führt das Gerät einen automatischen Reboot aus und verbindet sich danach per STA mit dem konfigurierten WLAN.

### Modbus aktivieren/deaktivieren

Unter **Config** kann Modbus komplett deaktiviert werden. In diesem Fall wird im Status keine Register‑Aktualisierung angeboten.

Über Modbus TCP (Port 502) sind höchstens 3 Verbindungen gleichzeitig möglich: evcc, ein weiterer Client und eine Reserve, damit evcc sich nach einem Netzwerkaussetzer sofort wieder verbinden kann. Weitere Verbindungen werden abgewiesen.

### Telnet-Debug (bei aktivem Modbus)

Wenn Modbus/RS485 aktiv ist, kann unter **Config** zusätzlich **Telnet-Debug aktiv (Port 23)** eingeschaltet werden.
Damit werden die Debug-Logs parallel zur seriellen Konsole über Telnet ausgegeben:

- `telnet <IP_DER_BOX> 23`
- alternativ: `nc <IP_DER_BOX> 23`

Bei deaktiviertem Modbus wird Telnet-Debug automatisch deaktiviert.

### Register der Wallbox ansehen

Ein eigenes Debug-Menü gibt es nicht (mehr). Die wichtigen Register stehen auf der **Statusseite** (Zustand, Ströme, Ladestrom, Fehler, Zähler); was im Hintergrund passiert, zeigt **Telnet-Debug**. Einzelne Register lassen sich über **Port 502** lesen: bei der Heidelberg mit jedem Modbus-TCP-Client (z. B. `mbpoll -m tcp -a 1 -0 -t 3 -r 5 -c 1 <IP_DER_BOX>` für Register 5, den Ladezustand), bei der ABL eMH1 als Modbus ASCII über TCP, z. B. `printf ':010300040001F7\r\n' | nc -q1 <IP_DER_BOX> 502` (Status, Register 0x0004). Dabei zählt die Grenze von 3 Verbindungen; evcc muss eine davon behalten.

### Ausfall von evcc (Watchdog)

Die Heidelberg hat einen Watchdog: Kommt für die Zeit aus Register 257 (Standard 15 s) keine Modbus-Anfrage, lädt sie nur noch mit dem Failsafe-Strom aus Register 262 (Standard 0 A, also kein Laden). Weil der ESP die Wallbox selbst alle 2 s abfragt, würde dieser Watchdog nie auslösen. Der ESP übernimmt ihn deshalb für evcc: Kommt von evcc so lange keine Anfrage, setzt er den Failsafe-Strom, und die Startseite zeigt `[evcc timeout]`. Sobald evcc wieder da ist, setzt es seinen Ladestrom selbst neu. evcc fragt im Normalbetrieb etwa alle 4 s an.

Ein Neustart von evcc, der länger als 15 s dauert, unterbricht das Laden deshalb kurz.

Als evcc zählt der Modbus-Client, der zuletzt geschrieben hat (erkannt an seiner IP-Adresse). Ein zweiter Client, der nur liest, etwa Home Assistant, hält den Watchdog deshalb nicht am Leben, wenn evcc ausfällt. Solange noch kein Client geschrieben hat, zählt jede Anfrage.

### Wallbox antwortet nicht

Antwortet die Wallbox im Betrieb 60 s lang nicht mehr (z. B. RS485-Kabel gelöst), zeigen Startseite (`[wallbox not responding]`) und Statusseite (Zeile `Wallbox`) das an, und evcc bekommt die Modbus-Meldung „gateway target device failed to respond“. Das Laden hat die Wallbox zu diesem Zeitpunkt über ihren eigenen Watchdog schon gestoppt. Sobald sie wieder antwortet, läuft alles ohne Neustart weiter. Es ist kein Fehlerzustand, der einen Reboot braucht.

## Fehlercodes

Erkennt der ESP einen Sicherheitsfehler, schaltet er beide Schütze ab und geht in den Zustand `Fault`. Die Statusseite zeigt dann `Safety Fault Code` und `Safety Fault`, das Ereignisprotokoll den Fehler mit Uhrzeit. evcc zeigt beim Ladepunkt den Fehler `invalid status: 11` (11 ist „Error“ in der Registerbeschreibung der Heidelberg); die Ursache steht nur auf der Statusseite. Der Fehler bleibt bis zum nächsten Neustart des ESP bestehen.

| Code | Bedeutung | Prüfen |
| ---- | --------- | ------ |
| `0xE101` | Beide Rückmelde-Eingänge der Schütze sind gleichzeitig aktiv. | Verdrahtung und Logik der Hilfsschalter |
| `0xE102` | Nach dem Umschalten kam die Bestätigung nicht rechtzeitig (Rückmelde-Eingang und/oder Phasenspannungen). | Schaltet das Schütz? Rückmelde-Eingänge, Phasenerkennung |
| `0xE103` | Ungültige Rückmeldung im Betrieb (`Running`): kein oder widersprüchliches Rückmeldesignal. | Hilfsschalter-Verdrahtung, stabile Eingänge |
| `0xE104` | Die Wallbox antwortet nach dem Einschalten 60 s lang nicht auf Modbus (z.B. nach einem Neustart). | RS485-Verdrahtung, startet die Wallbox überhaupt? Ein Neustart des ESP schaltet die Wallbox erneut aus und ein. |
| `0xE105` | Beide Schütze sind abgeschaltet, aber ein Rückmelde-Eingang ist nach 8 s noch aktiv (beim Umschalten oder beim Start des ESP). | Klebt ein Schütz? Hilfsschalter-Verdrahtung |

## ABL eMH1 (experimentell)

Statt der Heidelberg kann der ESP auch eine **ABL eMH1** (EVCC2/EVCC3-Controller, z. B. Typ 1W1121, Firmware 4.1) steuern. Getestet ist das mit einem Simulator (alle Umschalt- und Fehlerfälle), mit einer echten Box am Bus (Umschaltung über die Weboberfläche, ohne Schütz) mit einem Auto 1-phasig direkt an der Box und am 11.12.2026 mit eingebautem Schütz K1, Drehstrom und Auto: Umschalten unter Last durch evcc und über die Weboberfläche, PV-Regelung, Neustart des ESP beim Laden, Abschalten nur der Box und Stromausfall von Box und ESP zusammen.

### Aufbau (Variante B)

Die Wallbox bleibt unverändert. In einem eigenen Kasten neben der Wallbox sitzen der ESP (Dingtian DT-R002) mit Netzteil und ein **2-poliges Schütz K1 mit Hilfskontakt**, das **L2 und L3** vor dem FI der Wallbox schaltet. L1 und N gehen immer durch, die Box bleibt also auch beim Umschalten eingeschaltet. Die Zuleitung wird über Reihenklemmen durch den Kasten geschleift.

- **K1** wird über **RELAY2** angesteuert. Die Rückmeldung kommt vom **Öffner (NC, 21/22)** des Hilfskontakts auf **I2**, gegen GND.
- **RS485** geht an die RJ45- bzw. RJ12-Buchse der Box.
- Verdrahtung, Klemmenbezeichnungen, Pinbelegung und Prüfliste stehen in [docs/abl-emh1-wiring.md](docs/abl-emh1-wiring.md), als PDF in [docs/abl-emh1-wiring.pdf](docs/abl-emh1-wiring.pdf).
- **Vor dem ersten Laden** K1 mehrmals ohne Auto schalten. Dabei dürfen weder die Box neu starten noch FI oder RDC-MD der Wallbox auslösen.

Die Arbeiten dürfen nur von einer Elektrofachkraft ausgeführt werden; Hinweise dazu im Verdrahtungsplan.

### Einstellungen

Unter *Config* wird bei *Wallbox model* **ABL eMH1** gewählt und bei *ABL device ID* die Geräte-ID der Box eingestellt (1–16, Standard 1). Danach ist ein Neustart nötig. Ohne Auswahl bleibt es bei der Heidelberg.

Die Umschaltpause (*Phase switch delay*) gilt für beide Modelle; empfohlen sind 20 s.

### Ablauf beim Umschalten

1. Icmax `03E8`: Die Box nimmt den Ladestrom weg.
2. Warten, bis der Strom auf allen Phasen höchstens 0,5 A beträgt und das 1 s lang bleibt. Bei einer Box ohne Phasenstrommessung wartet der ESP 5 s nach dem letzten Ladezustand. Fließt nach 30 s noch Strom: Fehler `0xE201`, K1 bleibt, wie er ist.
3. `E0E0`: Die Box öffnet ihr eigenes Schütz und sperrt die Steckdose. Der ESP wartet, bis die Box E0 meldet; kommt E0 nicht innerhalb von 10 s: Fehler `0xE202`, K1 bleibt, wie er ist.
4. Nach E0 noch 1 s warten, damit das Schütz der Box sicher offen ist, und erneut prüfen, dass kein Strom fließt. Erst dann K1 schalten und die Rückmeldung abwarten (`0xE203`, wenn sie nach 5 s nicht passt).
5. Umschaltpause abwarten.
6. `A1A1`: Die Box gibt die Steckdose frei, das Auto lädt ohne Abstecken weiter (gemessen nach etwa 9 s).
7. Der ESP setzt den Ladestrom, den evcc zuletzt geschrieben hat.

**K1 schaltet nur, wenn das Schütz in der ABL offen ist.** Bei jeder Umschaltung, ob durch evcc oder über die Weboberfläche, setzt der ESP die Box vorher auf `E0E0`. Er schaltet K1 erst, wenn die Box E0 meldet, seitdem 1 s vergangen ist und kein Strom mehr fließt. An der Ladedose und damit am Ladegerät im Auto liegt beim Umschalten also keine Spannung an, und K1 schaltet nie unter Last. Im Test mit Auto hat E0 den Strom innerhalb von 1 s getrennt. Eine eigene Rückmeldung vom Schütz der ABL gibt es nicht; der ESP verlässt sich auf den Zustand, den die Box meldet. Die Ausnahme ist ein Absturz oder Stromausfall des ESP, siehe [Bekannte Grenzen](#bekannte-grenzen).

Während der Umschaltung sieht evcc weiter den Zustand von vorher. Schreibbefehle von evcc auf Zustand und Ladestrom hält der ESP zurück.

### evcc

evcc spricht mit dem ESP über das **ASCII-Protokoll per TCP**, Port 502. Der normale evcc-Treiber `abl` funktioniert damit ohne Änderung:

```yaml
chargers:
  - name: abl
    type: template
    template: abl
    modbus: rs485tcpip
    host: <IP des ESP>
    port: 502
    id: 1
```

Ohne Patch steuert evcc das Laden, umschalten lässt sich nur über die Weboberfläche des ESP. Für die automatische Umschaltung durch evcc braucht der Treiber einen kleinen Patch, der das Register `0x0036` liest und schreibt. Der Patch steckt im selben Branch wie der für die Heidelberg: [`1p3p-0.321.0`](https://github.com/jetronic18s/evcc/tree/1p3p-0.321.0).

### Überwachung

- **evcc-Watchdog:** Kommt 60 s lang keine gültige Anfrage von evcc, setzt der ESP Icmax auf `03E8`. Sobald evcc wieder da ist, setzt es seinen Ladestrom selbst.
- **Ladestrom:** Nach einem Stromausfall startet die Box mit ihrem Standardstrom (16 A). Der ESP vergleicht den Ladestrom der Box jede Sekunde mit dem von evcc und schreibt ihn bei einer Abweichung neu. Nach seinem eigenen Start setzt er `03E8`, bis evcc einen Strom schreibt. Den Bus zur Box startet er dabei vor dem Netzwerk: Nach einem gemeinsamen Stromausfall stand `03E8` 180 ms nach der ersten Antwort der Box, bevor das Auto erkannt war.
- **Neustart und OTA:** Vor einem Neustart stoppt der ESP das Laden und sperrt die Box (`E0E0`). Erst danach fällt K1 ab.
- **Startseite:** Die Zustandszeile hat dieselbe Form wie bei der Heidelberg, z. B. `3P Delay (delayed for 17340ms)` mit der Restzeit der Umschaltpause, `1P Fault [0xE201]`, dazu `[wallbox not responding]` und `[evcc timeout]`.
- **Statusseite:** Sie zeigt Zustand, Phasenströme, Icmax und eine Ladeleistung. Die Ladeleistung ist geschätzt, Phasenströme mal 230 V, weil die eMH1 keine Spannung misst. Einen Energiezähler hat die eMH1 nicht.

### Fehlercodes ABL

| Code | Bedeutung | Prüfen |
| ---- | --------- | ------ |
| `0xE201` | Der Strom ist vor dem Umschalten nicht innerhalb von 30 s auf 0 gegangen. | Reagiert das Auto auf die Stromvorgabe? |
| `0xE202` | Die Box ist vor dem Umschalten nicht auf E0 gegangen. | RS485, Geräte-ID |
| `0xE203` | Nach dem Schalten von K1 kam keine passende Rückmeldung. | Schaltet K1? Hilfskontakt NC an I2 |
| `0xE204` | K1 ist im Betrieb abgefallen oder angezogen, ohne dass geschaltet wurde. | Ansteuerung, Hilfskontakt |
| `0xE205` | Die Box antwortet beim Umschalten nicht. | RS485, Versorgung der Box |

Im Fehlerzustand setzt der ESP Icmax auf `03E8` und sperrt die Box mit `E0E0`, sobald kein Strom mehr fließt (spätestens nach 5 s). K1 bleibt, wie es ist, damit es nicht unter Last schaltet. evcc sieht den Zustand `F2`. Der Fehler bleibt bis zum nächsten Neustart des ESP bestehen.

### Bekannte Grenzen

- Stürzt der ESP ab oder verliert er beim 3-phasigen Laden seine Versorgung, fällt das Relais ab, und K1 trennt L2 und L3 unter Last. Das ist bei der Heidelberg genauso. K1 muss deshalb für das Abschalten des Ladestroms ausgelegt sein (AC-1). Geplante Neustarts stoppen das Laden vorher.
- Nach einem Start des ESP ist K1 aus (1-phasig). evcc schaltet danach bei Bedarf wieder um.
- Nach einem Neustart des ESP (auch OTA oder Stromausfall) mit angestecktem Auto meldet evcc eventuell einmal „car disconnected“, setzt den Lademodus auf den Standard zurück und beginnt eine neue Ladesitzung.
- Nach dem Auslösen des FI in der Wallbox verliert die Box ihre Phasenstrommessung (Zustand C3, Ströme „n/a“), bis sie einmal ganz stromlos war. evcc sieht in der Zeit 0 W, obwohl das Auto lädt.
- Umschalten über die Weboberfläche ist nur sinnvoll, wenn evcc die Phasen fest auf 1 oder 3 stellt. Steht evcc auf „Auto“, schaltet es gleich wieder zurück.

Messwerte und Registerbeschreibung: [docs/abl-emh1.md](docs/abl-emh1.md). Entwurf und Ablauf im Detail: [docs/abl-emh1-design.md](docs/abl-emh1-design.md).

## Darf ich das?

**Nope!**

Nach [§13 Abs. 2 Satz 4 NAV](https://www.gesetze-im-internet.de/nav/__13.html "Niederspannungsanschlussverordnung ") darf das ...
> [...] nur durch ein in ein Installateurverzeichnis eines Netzbetreibers eingetragenes Installationsunternehmen durchgeführt werden [...].

## Ist das sicher?

Da jegliche Kommunikation mit der Wallbox über den ESP läuft ist sichergestellt, dass während des Umschaltvorgangs keine anderen Befehle an die Wallbox gesendet werden.

In der Steuerung sind der Leistungsteil und die Logik strikt getrennt - der Mikrocontroller steuert über seine GPIOs nur die Relais, die wiederrum die Schütze ansteuern. Über Hilfsschalter an den Schützen kann der Mikrocontroller den aktuellen Zustand auslesen - durch die Hilfsschalter sind auch die Strompfade zwischen AC und DC physisch getrennt. Die beiden Schütze sind elektrisch gegeneinander verriegelt - es kann also immer nur ein Schütz angezogen sein. Eine versehentliche Umschaltung während eines Ladevorgangs ist also ausgeschlossen. Selbst im Worst-Case wird die Wallbox durch den Aufbau in jedem Fall (wenn auch nur sehr kurz) vom Strom getrennt bevor sich die Phasenkonfiguration ändert - damit muss jedes Fahrzeug umgehen können.

## Kann ich mal sehen?

Klar!

![Bild vom inneren des Kasten](docs/kasten.jpg)
Alternative:
![Bild von einem weiteren Kasten](docs/kasten2.jpg)
Einen [Schaltplan](docs/Wallbox_1p3p_Umschaltung.pdf) gibt es auch.

## Aber, warum ...?

### ... Hilfsschalter an den Schützen?

Ja, der ESP weiß was er auf den GPIOs ausgegeben hat und könnte einfach dran glauben, dass der Rest sich wie geplant verhält. Bei den ersten Tests mit Solid State Relais hat sich aber gezeigt, dass die Schütze noch einige Sekunden angezogen bleiben, nachdem der GPIO auf `LOW` gesetzt wurde. Darüber hinaus lässt sich ein klebendes Schütz eindeutig erkennen - das ist mir mit meinem 1P Schütz nach wenigen Tagen passiert.

### ... nicht einfach NodeRED und ein Shelly

Die Gesamtleistung der meisten Shelly liegt unter den benötigen 16A bzw. 48A (3 * 16A) bei 230V. Das Hauptproblem ist aber, dass die Kommunikation mit der Wallbox am Shelly vorbei läuft - dadurch ist es möglich, dass kurz vor dem Umschalten der Ladevorgang wieder gestartet wird und das Fahrzeug es nicht verträgt, dass während eines laufenden Ladevorgangs Phasen verschwinden oder zugeschaltet werden. Im schlimmsten Fall fängt es an zu brennen.

### ... ist dann mein Auto abgefackelt?

Das kann dir [dein Elektriker](#darf-ich-das) sicher beantworten.

### ... Schütze von 2 verschiedenen Herstellern?

Der Hersteller ist egal, die Leistung ist wichtig und brummfrei kann bei EMV helfen. Ursprünglich hatte ich beide Schütze von Hager, aber der 1P Schütz war nicht brummfrei und hat Störungen verursacht die manchmal zum Reboot des ESP führten. Da es keinen passenden Schütz von Hager gab, hab ich einen von ABB verbaut.

### ... hast du nicht *XYZ*, dass wär doch viel einfacher / besser / schöner?

Wenn du Ideen hast, [immer her damit](https://github.com/zivillian/heidelberg-1p3p/issues/new).

## Einkaufszettel

Folgende Artikel hab ich verbaut (**keine** Affiliate Links):
| Beschreibung                      | Artikel
| --------------------------------- | -------
| Schütz 1S/1Ö 20A                  | [ABB ESB20-11N-06](https://new.abb.com/products/de/1SBE121111R0611/esb20-11n-06)
| Hilfsschalter                     | [ABB EH04-11N](https://new.abb.com/products/de/1SAE901901M1011/eh04-11n)
| Schütz 3S/1Ö 25A                  | [Hager ESC428S](https://hager.com/de/katalog/produkt/esc428s-installationsschuetz-brumm-25a-3s1oe-230v)
| Hilfsschalter                     | [Hager ESC080](https://hager.com/de/katalog/produkt/esc080-hilfsschalter-6a-1s1oe)
| Netzteil                          | Ich habe ein [MeanWell HDR-15-5](https://www.amazon.de/dp/B06XWQSJGW) im Einsatz, da ich zuerst eine andere Platine genutzt habe. Für das Dingtian Board besser die [12V Variante](https://www.amazon.de/dp/B06XWSYRCF) nehmen.
| ESP / Modbus / Relais Platine     | [Dingtian DT-R002 mit RS485](https://www.dingtian-tech.com/en_us/relay2.html)<br/> Bei der Bestellung unbedingt angeben, dass du ein DEV Board haben möchtest - [ansonsten kann da keine eigene Firmware aufgespielt werden](https://templates.blakadder.com/dingtian_DT-R008.html#warning).<br>Das Pinout zum flashen findet man hier: [Link](docs/Dingtian%20Relay%20Board%20ESP32%20Flash%20Pinout.jpg)
| Befestigung Platine               | Ich habe mir einen Hutschienenadapter drucken lassen, aber es gibt auch [passende Gehäuse](https://www.dingtian-tech.com/img/2channel/DIN35.jpg).
| AC Verteilung / Klemmen           | [Phoenix PT-6](https://www.phoenixcontact.com/de-de/produkte/durchgangsklemme-pt-6-3211813) ([Deckel](https://www.phoenixcontact.com/de-de/produkte/abschlussdeckel-d-pt-6-3212044), [Brücken](https://www.phoenixcontact.com/de-de/produkte/steckbruecke-fbs-2-8-3030284) und [Endhalter](https://www.phoenixcontact.com/de-de/produkte/endhalter-clipfix-35-5-3022276) nicht vergessen)<br>Es geht auch PT-4, aber du willst die Wallbox in jedem Fall mit ausreichendem Querschnitt anschließen und kein 6mm² in die PT-4 fummeln.
| DC Verteilung / Klemmen           | [Phoenix PT 2,5](https://www.phoenixcontact.com/de-de/produkte/mehrleiterklemme-pt-25-quattro-3209578) ([Deckel](https://www.phoenixcontact.com/de-de/produkte/abschlussdeckel-d-st-25-quattro-3030514) und [Brücke](https://www.phoenixcontact.com/de-de/produkte/steckbruecke-fbs-2-5-3030161) nicht vergessen)
| Kabel                             | [H07 V-K 6mm²](https://www.hornbach.de/shop/Aderleitung-H07-V-K-1x6-mm-schwarz-Meterware/5188575/artikel.html) (schwarz) für den Leistungsteil
| Kabel                             | H07 V-K 1,5mm² [blau](https://www.stex24.de/124831-h07v-k-einzelader-pvc-dunkelblau-4520141) und [braun](https://www.stex24.de/124829-nyy-o-einzelader-pvc-braun-4520031) für die Ansteuerung der Schütze
| Kabel                             | [H05 V-K 0,5mm²](https://www.stex24.de/124802-h05v-einzelader-pvc-orange-4510091) für den DC Teil
