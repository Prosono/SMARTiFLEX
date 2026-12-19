## Etter reinstallasjon

1. Hent en ny engangskode under «Enheter og integrasjoner» for det samme hjemmet i SMARTi Flex. Koble til med koden i Home Assistant.
2. Se under «Dine enheter» før du legger til noe nytt. Åpne den eksisterende enheten og velg «Kontroller kobling». Hvis to har samme navn, sammenlign type og effekt før du velger.
3. Velg enhet og effektmåler i Home Assistant. Kontroller effekten og tidsgrensen og godkjenn måledelingen. Velg separat om du ønsker å tillate styring.

Den eksisterende enheten beholder historikken. Hvis du er usikker på hvilken enhet du skal velge, lar du koblingen stå ubekreftet. Enheter med uavklart styring kan først kobles til når styringen er avklart.

## Hvis SMARTi Flex ikke kan lese oppsettet

### Hent tilbake enhetskoblinger fra et skadet eldre oppsett

Fra 0.9.16 kan appen vise en forhåndsvisning når den finner lesbare enhetskoblinger og kan knytte dem til det opprinnelige anlegget. Den skadede filen forblir urørt mens du ser gjennom listen.

1. Sammenlign enhetene og effektmålerne i listen med det du forventer. Hvis listen er ufullstendig, sjekk først om du har en fungerende sikkerhetskopi under Innstillinger → System → Sikkerhetskopier i Home Assistant.
2. Velg «Gjenopprett enhetskoblinger» for å lagre koblingene som vises. Appen tar vare på originalfilen lokalt. Tidligere tilkoblingsnøkler og styringstillatelser brukes ikke på nytt.
3. Åpne Min side → Enheter og integrasjoner → Integrasjoner → Home Assistant. Velg «Generer ny kode» for det samme hjemmet. Skriv koden i HA-appen.
4. Åpne hver enhet og velg «Kontroller kobling». Bekreft riktig enhet, effektmåler, maksimal effekt og tidsgrense. Godkjenn måledeling når oppsettet stemmer. Styring er et separat valg som er av som standard.

Hvis ingen liste vises, ta vare på den korte feilmeldingen med filstørrelse og tegnnummer. Unngå å avinstallere appen eller opprette et nytt hjem.

### Automatisk gjenoppretting og sikkerhetskopier

Fra versjon 0.9.15 lagrer appen en kontrollert kopi av det siste lesbare oppsettet. Hvis hovedfilen blir uleselig, kan appen gjenopprette en kopi som stemmer med den lagrede sjekksummen. Kontroller enhetene og styringstillatelsene etter gjenoppretting.

Hvis appen stopper ny styring og paring, må du kontrollere enhetene i Home Assistant. Ved en lagringsfeil må du også kontrollere ledig plass. Appen fortsetter å prøve å tilbakeføre pågående styring fra den separate journalen.

Hvis feilen var der før oppdateringen, kan den lokale kopien mangle. Behold installasjonen. Hvis appen ber om en sikkerhetskopi, velg en fungerende Home Assistant-sikkerhetskopi fra før feilen og gjenopprett bare SMARTi Flex. Kontroller at enhetene og tillatelsene fortsatt er riktige, og oppdater appen igjen hvis en eldre versjon ble gjenopprettet.

Ikke del lokale datafiler eller sikkerhetskopier i feilrapporter. De kan inneholde tilgangsnøkler og informasjon om hjemmet ditt.

# Felles styringssamtykke – HA 0.9.0

Kunden velger enhet, effektsensor, tidsgrense og eksplisitt styringssamtykke i HA.
Avkrysningen er av som standard. Måledeling kan brukes uten styringssamtykke.
Eksisterende serverlagrede samtykker beholdes ved oppdatering.

Endringer sendes med forventet samtykkeversjon og unik forespørsels-ID.
Gjentakelse etter tapt svar er idempotent. En forsinket godkjenning kan ikke
overstyre en nyere portalendring; kunden må bekrefte et nytt ja ved konflikt.
Tilbaketrekking forsøkes igjen med fersk versjon dersom det er nødvendig.

Ved tilbaketrekking sperres lokal utførelse før nettverkskall. Sperren og køen
lagres på disk. Pågående styring tilbakeføres gjennom eksisterende journal og
retry-løp. Serveren stopper ventende kommandoer og ber utførte kommandoer om
 tilbakeføring. Ved nettbrudd gjelder lokal sperre straks, mens UI viser at
serversynkronisering venter. Normal synkronisering går hvert 15. sekund.

Begge apper bruker samme serverberegnede status. Grønt krever samtykke, fersk
kontakt, støttet styring, ferske målinger og lokal/servermessig styringsklarhet.
Rødt angir manglende samtykke, suspensjon eller utilgjengelig enhet/HA. Oransje
angir venting, sperrer eller styringsfeil. HA overstyrer gammel serverstatus ved
frakobling eller lokalt usynkronisert samtykke. Tekst forklarer alltid fargen.
Grønn statusring animeres med respekt for redusert bevegelse.

Ingen ekstra portalaktivering er nødvendig for samtykke gitt i HA. NODES-
godkjenning, porteføljemedlemskap, gyldig handel og effekt-/tidsgrenser er fortsatt
markedsvilkår. Når installert effekt er ukjent, brukes kundens oppgitte
fleksibilitetsgrense som styringsgrense. Kjent installert effekt begrenser fortsatt;
vi oppretter ikke en fiktiv verdi for fysisk installert effekt.

Tester dekker samtykke begge veier, idempotens, konflikter, varig offline-
tilbaketrekking og tilbakeføring av utført kommando. Visuell HA-kontroll er gjort
med fiktive enheter. Fysisk ende-til-ende-verifisering krever oppdatert HA-app og
en separat autorisert aktivering.


Se README for installasjon og tilkobling.
