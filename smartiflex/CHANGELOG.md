## 0.9.17

- Etter reinstallasjon kan du koble til enhetene som allerede finnes i samme hjem. Velg «Kontroller kobling» på hver enhet for å beholde historikken.
- Velg riktig enhet og effektmåler i Home Assistant. Måledeling starter først når koblingen er bekreftet. Styring krever egen tillatelse.
- Hvis det finnes uavklarte koblinger, ber appen deg bekrefte at en ny enhet faktisk er en annen enhet. To enheter kan ha samme navn.

## 0.9.16

- Hvis oppsettet ble skadet før 0.9.15, kan appen nå vise hvilke enhetskoblinger den klarer å lese. Du velger selv om du vil hente dem tilbake. Den skadede originalen beholdes lokalt.
- Hent en ny engangskode for samme hjem og kontroller hver kobling. Måledeling er av til koblingen er godkjent. Styring krever egen tillatelse.
- Appen viser hvor lesingen stopper. Hvis det opprinnelige anlegget ikke kan bekreftes, må du bruke en fungerende sikkerhetskopi.
- Appen lagrer ikke lenger en kopi av serverens planleggingshistorikk for hver enhet.

## 0.9.15

- Retter en feil som fikk statussiden til å stoppe når det lokale oppsettet var skadet.
- Lagrer en separat kopi av siste gyldige oppsett og kontrollerer den mot en sjekksum før automatisk gjenoppretting. Måleoppdateringer lagres samlet.
- Ved uleselig oppsett uten bekreftet kopi stanses ny styring og paring. Appen bevarer originalfilen og fortsetter å forsøke tilbakeføring av pågående styring fra den separate journalen.
- Hvis oppsettet allerede var skadet før oppdateringen, kan du måtte gjenopprette SMARTi Flex fra en fungerende sikkerhetskopi i Home Assistant fra før feilen. Kontroller enhetene og styringstillatelsene etterpå.

## 0.9.14

- Velg 1, 2, 3 eller 4 timer som maksimal sammenhengende utkobling per enhet. Nye enheter får 1 time som standard.
- Grenser under én time justeres til én time, også for frakoblede enheter. Andre grenser rundes ned til hele timer, høyst fire.
- Oppdateringen beholder samtykke, pauser og avtalt sluttid for pågående styring.

## 0.9.13

- Retter en feil der tilleggets egne tilbakeføringskommandoer kunne tolkes som manuelle endringer og stoppe nye forsøk etter en delvis tilbakeføring.
- Kontrollerer nyere manuelle endringer mellom tilbakeføringskommandoer, slik at brukerens nye innstillinger ikke overskrives.
- Bevarer avgrenset diagnostikk om tilbakeføring for oppfølging på Flex-serveren. En HA-bekreftelse er fortsatt ikke bevis på fysisk levert effekt.
- Eksisterende tilkobling og enhetsoppsett beholdes. Oppdater tillegget i Home Assistant for å ta rettelsen i bruk.

## 0.9.12

- Viser varsler i appen når en markedsaktivering er blokkert, uteblitt eller delvis utført, og status mens aktiveringen pågår.
- Varslene gjelder enhetene i denne installasjonen. Tidligere status merkes «Sist kjent» ved frakobling eller utløpt aktiveringsperiode.
- Ingen endring i styringstillatelser, måledeling eller fysisk enhetsstyring.

## 0.9.11

- Oppdateringsmåten for effektsensoren oppdages automatisk. Brukeren trenger ikke velge mellom regelmessig rapportering og verdiendringer.
- Effekten velges med en skyveknapp eller et nøyaktig wattfelt. Tilgjengelig sensorhistorikk foreslår maksimal effekt som brukeren kan kontrollere.
- Uendrede verdier bekreftes med eget avlesningstidspunkt uten å gjøre gammel måletid ny.
- Nytt gjennomsiktig SMARTi-ikon med FLEX under symbolet.

## 0.9.10

- «Åpne min side» åpner https://flex.smarti.dev i en ny fane.
- Nye tilkoblinger bruker fast serveradresse; bare engangskoden må fylles inn.
- Eksisterende tilkoblinger og enhetsoppsett beholdes.
- Oppdatert hjelp og feilmeldinger for produksjon.

## 0.9.8

- Maksimal effekt i watt er påkrevd ved oppretting og redigering.
- Oppgitt effekt synkroniseres som installert effekt gjennom Flex til NODES.
- Tydelig skille mellom oppgitt effekt, sanntidsmålinger og løpende planleggingsestimat.
- Inkluderer 0.9.7: behold enhetsoppsett ved frakobling, kontroller riktig installasjon ved ny paring og håndter fjerning fra portalen etter trygg tilbakeføring.

# 0.9.4

- Automatisk statusoppdatering hvert tredje sekund mens appen er synlig.
- Henter status straks fanen åpnes igjen eller nettforbindelsen kommer tilbake.
- Hindrer at eldre svar overskriver nyere status; status hentes uten nettlesercache.
- Tidsavbrudd og automatisk nytt forsøk ved nettfeil.

# 0.9.3

- Holder pågående aktivering gjennom nettbrudd og omstart frem til avtalt slutt.
- Forsøker AV på nytt ved midlertidige HA-feil og manuell PÅ.
- Ingen tilbakeføring som følge av utløpt heartbeat alene.
- Eksplisitt stopp og tilbaketrukket samtykke gjelder fortsatt.
- Tidsfestede logger med tilbakeføringsårsak. Krever oppdatert SMARTi-server.

# 0.9.1

- Viser status og gjenstående innlæringstid på enheten.
- Ukjent effekt starter 24 timers innlæring i SMARTi-backenden.
- Tydeligere samtykkesynkronisering uten ekstra portalgodkjenning.

# Endringslogg

## 0.9.0

- Styringssamtykke ved registrering og tilbaketrekking direkte i HA.
- Felles versjonert samtykke og styringsstatus med SMARTi Flex.
- Varig lokal sperre ved nettbrudd og automatisk ettersynkronisering.
- Grønn, rød og oransje statusring og overordnet forbindelsesstatus.
- Krever oppdatert SMARTi-server med agent-samtykkeendepunkt.

## 0.8.6

- Varige tilbakeføringsforsøk med økende intervall opptil 60 sekunder.
- HA-integrasjonens kontekstendring alene blokkerer ikke tilbakeføring.
- Gjentar delvis tilbakeføring av modus og innstillinger; opprinnelig av-tilstand forblir av.
- Viser antall tilbakeføringsforsøk og tidspunkt for neste kontroll.
- Bevarer sperre ved nyere eksplisitt brukerendring. Fysisk verifikasjon gjenstår.

## 0.8.5

- Venter på faktisk HA-status etter servicekall, med begrenset bekreftelsestid og kontroll av aktiveringens sluttid.
- En enkelt synkroniseringsfeil avslutter ikke lenger en fortsatt gyldig styringstillatelse.
- Stopp, utløpt periode og utløpt serverkontakt tilbakefører fortsatt enheten.
- Regresjonstester dekker forsinket bryter-/termostatstatus og midlertidig synkroniseringsfeil. Fysisk ende-til-ende-test gjenstår.

## 0.8.4

- Retter lokal styringssperre som ble stående etter entitetsredigering.
- Frigir redigeringssperren først etter vellykket konfigurasjonssynkronisering. Portalens samtykke gjelder fortsatt.

## 0.8.3

- Bevarer aktive utkoblinger og opprinnelig enhetstilstand ved oppdatering og omstart.
- Bekrefter aktive kommandoer med serveren før tilbakeføringskontrollen starter.
- Venter ved oppstart dersom HA eller serveren starter, uten å forlenge leveringsperioden.
- Utløpte eller tilbakekalte aktiveringer tilbakeføres.
- Overgangen fra eldre versjoner kan fortsatt tilbakeføre ved avslutning av gammel app. Ingen programvare kan håndheve av-modus mens HA er utilgjengelig.

## 0.8.2

- Endre styreentitet og effektsensor fra enhetsvinduet.
- Viser faktisk HA-status lokalt og i SMARTi Flex-portalen: på, av, varmer, kjøler og hviler.
- Eldre status merkes sist kjent. Entitets-ID-er forblir lokale.
- Entitetsbytte krever at tidligere styring er tilbakeført.

## 0.8.1

- Holder enheten avslått under en aktiv styringsperiode; manuell påslåing slås av igjen ved neste lokale kontroll (normalt hvert andre sekund).
- Beholder opprinnelig tilstand for tilbakeføring ved periodeslutt eller stopp av styring.
- En tilbakeføringsfeil på én enhet trekker ikke tilbake tillatelsen for andre enheter.
- Godtar asynkrone HA-oppdateringer mens termostaten bekrefter avslått tilstand.
- Krever at appen kjører og har kontakt med HA og gyldig styringstillatelse. Dette er programvarestyring, ikke en fysisk sperre.

## 0.5.0

- Lokal tillatelse for av/på-pilot per bryter. Fysisk styring er av som standard og krever separat åpning på SMARTi-serveren.
- Varig tilbakeføringsjournal før styring, lokal overvåker og tilbakeføring ved utløp, pause, frakobling eller omstart.
- Resultatkvitteringer lagres og sendes på nytt; doble kommandoer og nyere manuelle endringer håndteres.
- Synlig stoppknapp og oppfølging når tilbakeføring må kontrolleres.
- Målinger og kommunikasjonstester fungerer fortsatt uten fysisk tillatelse. Ingen markedsordre eller utbetaling opprettes av appen.
- Krever oppdatert SMARTi-backend (migrering h031e0a8b719). Test på egnet utstyr før fysisk pilotbruk; brytere uten kontakt kan ikke garanteres tilbakeført.

## 0.4.1

- Endringsrapportering er standard for nye enheter og eldre oppsett uten rapporteringsvalg.
- Eksplisitt valgt regelmessig rapportering beholdes.
- Oppdatert portal viser videreførte, nylig kontrollerte verdier som aktive med søyler.

## 0.4.0

- Ny innstilling per enhet: regelmessig rapportering eller bare ved verdiendring.
- Videreførte verdier beholder sensorens tidspunkt og får separat kontrolltid fra HA.
- Utilgjengelige sensorer stopper sending; portalstatus utløper etter 45 sekunder.
- Videreførte verdier brukes ikke som verifisert fleksibilitet.
- Krever oppdatert SMARTi-backend og portal (migrering b27c419a8801).

## 0.3.1

- Rettet hjelpetekst: kommunikasjonstest krever ikke måledata eller positivt effektanslag.
- Tilhørende rettelse i SMARTi-backend og portal er nødvendig.

## 0.3.0

- Rediger eksisterende enheter: navn, valgt enhet/effektsensor, effektanslag og lokal varighet.
- Endringer synkroniseres til backend med samme enhets-ID; kommunikasjonstest må aktiveres på nytt.
- Målinger fra siste døgn sendes med opprinnelig tidspunkt. Eldre enn 45 sekunder gir fortsatt ingen tilgjengelig fleksibilitet.
- Målestatus per enhet viser sensorverdi, tidspunkt, leveringsstatus og konkrete feil.
- Feil ved sending for én enhet stopper ikke resten.
- Krever oppdatert SMARTi-backend med endepunktet for enhetskonfigurasjon.

## 0.2.0

- Ny veiviser: velg enhet, bekreft måling og legg til.
- Søkbare enheter og effektmålinger med navnebaserte forslag som brukeren må bekrefte.
- Automatisk navn, tidsgrenser i minutter og justerbart effektanslag fra fersk måling.
- Eksplisitt samtykke før deling; ingen automatisk aktivering for styring.
- Allerede valgte enheter og målinger skjules fra valgene.
- Kompakt tilkoblingsstatus, tydelig lokal pause og responsivt oppsett uten brede nedtrekkslister.

## 0.1.1

- Forklarer hvorfor localhost og Home Assistant-/Nabu Casa-adresser ikke er SMARTi-backenden.
- Egne feilmeldinger for utløpt kode, utilgjengelig server og feil serversvar.
- Tydeligere veiledning om HTTPS-adressen i tilkoblingsskjemaet.

## 0.1.0

- Første utviklingsutgave som Home Assistant App.
- Utgående HTTPS-tilkobling med engangskode.
- Lokal enhetsbinding og effektsensorer i W/kW.
- Lokal pause, samtykkekontroll og varighetsgrenser.
- Persistente kvitteringer for kommunikasjonstester uten fysisk styring.
- SMARTi-logo og mørkt/oransje brukergrensesnitt.

## 0.9.7
- Bevar enheter, sensorkoblinger og oppsett ved lokal frakobling.
- Koble til samme installasjon igjen uten nye enhets-ID-er; avvis kode for feil anlegg.
- Vis at oppsettet er bevart, og forklar frakobling uten sletting.
- Motta fjerning fra Flex-nettappen og behold lokal kobling til tilbakeføring er bekreftet.
- Bevar kontrolljournal og ventende tilbakekallinger; ikke gjenopprett usendte samtykker.
- Krever oppdatert Flex-server (utrullet 3. oktober 2026).

