# Three-way Match Webapp

FastAPI-webapp voor het uitvoeren van een 3-way match audit op inkooporder, goederenontvangst en factuur.

## Snel starten

```bash
cd webapp
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python run.py
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000).

## Wat het doet

Vergelijkt drie documenten op:

- **Header** — PO-nummer, documentnummer en leveranciernaam: aanwezig en consistent; vermeld totaal = som van de regels
- **Regelniveau** — per SKU: aantallen (PO ↔ GRN ↔ factuur), stukprijzen (PO ↔ factuur), regeltotalen
- **Documenttotaal** — PO vs factuur binnen tolerantie

En geeft per regel én overall een oordeel: `MATCH` / `WARNING` / `FAIL`.

## Invoercontrole in drie lagen

Elke regel heeft één eigenaar. Een ongeldig document wordt geweigerd (HTTP 400) en de match draait dan niet. De foutmelding begint met de bestandsnaam, zodat je ziet welke van de drie uploads je moet aanpassen.

| Laag | Bestand | Controleert |
|---|---|---|
| Parser | `app/services/parsers.py` | Bestandsformaat, getalnotatie, aliaskolommen, platte CSV, formulecellen en limieten |
| Datavalidatie ([pandera](https://pandera.readthedocs.io/)) | `app/services/validation.py` | Verplichte velden, bereik van bedragen, aantal × stukprijs = regeltotaal (± €0,01) en één stukprijs per SKU |
| Matcher | `app/services/matcher.py` | De vergelijking zelf. Herhaalt de belangrijkste controles als vangnet voor wie de matcher direct aanroept |

Alle regels staan onder [Invoercontrole en beveiliging](#invoercontrole-en-beveiliging).

## Ondersteunde formaten

CSV en JSON. Kolomnamen worden flexibel herkend: `quantity`/`qty`, `unit_price`/`price`, `line_total`/`amount`, etc.

### Voorbeeldstructuur — JSON

```json
{
  "po_number": "PO-2025-0142",
  "supplier": "ACME Industrial BV",
  "date": "2025-08-14",
  "lines": [
    { "line_number": 1, "sku": "SKU-A100", "description": "Widget A", "quantity": 50, "unit_price": 24.50, "line_total": 1225.00 }
  ],
  "total": 1225.00
}
```

### Voorbeeldstructuur — CSV (twee blokken)

```csv
field,value
po_number,PO-2025-0142
supplier,ACME Industrial BV

line_number,sku,description,quantity,unit_price,line_total
1,SKU-A100,Widget A,50,24.50,1225.00
```

Voorbeeldbestanden staan in [`sample_data/`](sample_data/).

## Invoercontrole en beveiliging

De match faalt dicht (*no silent pass*): een controle die niet kan worden uitgevoerd, levert `FAIL` op en nooit een stille `MATCH`.

**Geweigerd door de parser** (foutmelding, geen resultaat):

- groter dan 1 MB per bestand, of meer dan 5000 regels;
- een Excel-, zip-, PDF- of ander binair bestand, ook als het `.csv` heet. Exporteer Excel als CSV (UTF-8);
- een MIME-type dat niet bij CSV of JSON hoort;
- een tekstcel die begint met `=`, `+`, `-` of `@`. Een spreadsheet voert zo'n cel uit als formule (CSV-/formule-injectie). Dit geldt ook voor stuurtekens;
- getallen die niet eindig, negatief of dubbelzinnig zijn: `NaN`, `inf`, `1e309`, `-5`, en `1,000` of `1.000` (gebruik `1000`);
- twee kolommen voor hetzelfde gegeven met verschillende waarden, zoals `quantity` 20 en `quantity_billed` 22;
- een platte CSV waarvan de regels naar verschillende PO's of leveranciers verwijzen;
- regels na een lege regel die een tweede regelblok vormen.

**Geweigerd door de datavalidatie** (pandera):

- een ontbrekend documentnummer, ontbrekende PO-referentie of ontbrekende leveranciersnaam;
- een ontbrekend aantal, of een ontbrekende stukprijs op de PO of factuur;
- aantal × stukprijs ≠ regeltotaal op een regel;
- hetzelfde artikel op meerdere regels met verschillende stukprijzen.

**`FAIL` in de match:**

- een vermeld documenttotaal dat afwijkt van de som van de regels;
- een gefactureerde regel die niet op de goederenontvangst staat;
- afwijkingen tussen PO, ontvangst en factuur buiten de toleranties.

De matcher geeft ook `FAIL` op alle regels van de datavalidatie. Dat vangnet geldt voor wie de matcher direct aanroept, zonder de parser.

Gebruik bij een directe aanroep van `three_way_match()` dezelfde documentvelden als in het JSON-voorbeeld. Vul `total` alleen in als het brondocument een bedrag vermeldt. De matcher berekent een ontbrekend totaal uit de beschikbare regeltotalen en vergelijkt een vermeld PO- of factuurtotaal met de regelsom zodra alle regeltotalen beschikbaar zijn. Een goederenontvangst mag zonder prijsgegevens en totaal worden verwerkt. Voor auditreplay leest `parse_document()` elk origineel bestand voordat de matcher de drie documenten vergelijkt.

**HTTP:**

- Content-Security-Policy zonder inline scripts of styles;
- `X-Frame-Options: DENY` en `nosniff`;
- HSTS achter HTTPS;
- `Cache-Control: no-store` op matchresultaten;
- cookies met `SameSite=Lax`, en `Secure` over HTTPS. De cookies bevatten alleen een taal- of themakeuze.

Toleranties liggen tussen 0 en 100.

**Wat er níét is:** inloggen en rate limiting. Zet daarvoor een reverse proxy of de beveiliging van het hostingplatform voor de app als hij niet publiek hoort te zijn.

### Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

## API

Er is ook een JSON-endpoint voor programmatische matches:

```bash
curl -X POST http://127.0.0.1:8000/api/match \
  -F po_file=@sample_data/po_sample.csv \
  -F grn_file=@sample_data/grn_sample.csv \
  -F invoice_file=@sample_data/invoice_sample.csv
```

## AI-beoordeling (optioneel)

"Match uitvoeren" stuurt de bestanden naar `POST /match/explain`. Dat draait eerst de gewone regelgebaseerde match (Run 1, in Python, met uw toleranties): dat is het oordeel. Daarna volgt, alleen als `GEMINI_API_KEY` is gezet, een adviserende beoordeling door Google Gemini:

- het model mag één keer de match draaien met eigen toleranties (Run 2, begrensd tot 0–1);
- de zichtbare toelichting bevat de vereiste JSON-velden. Interne modelredenering blijft buiten het advies. De toelichting wordt afgekeurd als die het oordeel van Run 1 tegenspreekt;
- bij een onvolledig modelantwoord of ontbrekende Run 2 verschijnt alleen de onderbouwde regelgebaseerde uitkomst en de melding over de AI-status;
- de voettekst en de downloadbare audittrail (`audit_trail.json`, met SHA-256-hashes van de invoer) zeggen of er gegevens naar Google zijn gestuurd.

Zonder sleutel wordt niets verstuurd en toont de pagina alleen de regelgebaseerde match. JSON-variant: `POST /api/match/explain`. Er is geen rate limiting; elke aanroep met sleutel kost quotum bij Google.

## Structuur

```
webapp/
  app/
    main.py                 # FastAPI routes
    security.py             # Uploadlimiet en security headers (ASGI-middleware)
    services/
      parsers.py            # CSV/JSON → canonieke shape
      validation.py         # pandera-schema's: datakwaliteit vóór de match
      matcher.py            # Header + regel + totaal check
      agent.py              # Optionele adviserende AI-beoordeling (Gemini)
      audit_log.py          # Audittrail met SHA-256-hashes, voor heruitvoering
    skills/                 # SAAF-skill: match + AI-beoordeling als functie
    templates/              # Jinja2 (index + result)
    static/                 # style.css en de scripts voor thema, taal en presets
  sample_data/              # Voorbeeld-PO, GRN, factuur (klein, 50 en 520 regels)
  tests/                    # pytest
  run.py                    # Launcher
```

## Tolerantie-instellingen

Op de startpagina zijn vier tolerantievelden instelbaar. Elke tolerantie is een aparte, onafhankelijke drempel — ze overrulen elkaar niet.

| Veld | Default | Betekenis | Check in de matcher |
| --- | --- | --- | --- |
| **Stukprijs (€)** | 0,01 | Toegestane afwijking op *unit price* tussen PO en factuur | per regel |
| **Aantal (eenheden)** | 0 | Toegestane afwijking op *quantity* tussen PO, GRN en factuur | per regel, in alle drie de paren |
| **Regeltotaal (€)** | 0,01 | Toegestane afwijking op *line amount* tussen PO en factuur | per regel (vangt afrondings- of herberekeningsverschillen op) |
| **Documenttotaal (€)** | 0,05 | Toegestane afwijking op *grand total* tussen PO en factuur | document-niveau |

### Snelkeuze-presets

Onder de velden zitten drie knoppen die alle vier de waardes in één klik zetten:

| Preset | Stukprijs | Aantal | Regeltotaal | Documenttotaal | Wanneer |
| --- | --- | --- | --- | --- | --- |
| **Strikt** | 0 | 0 | 0 | 0 | Alle afrondings- en herberekeningsverschillen tellen mee. Voor forensische/juridische reviews. |
| **Standaard** | 0,01 | 0 | 0,01 | 0,05 | De defaults. Standaard-cent-afrondingen worden toegestaan. |
| **Soepel** | 0,10 | 1 | 1,00 | 5,00 | Grove triage, voor eerste-pas sweeps door historische data. |

### Overridebaar per request

Alle vier zijn ook `Form`-parameters op `/match` en `/api/match`, dus je kunt ze per curl/script-call overridden:

```bash
curl -X POST http://127.0.0.1:8000/api/match \
  -F po_file=@sample_data/po_sample.csv \
  -F grn_file=@sample_data/grn_sample.csv \
  -F invoice_file=@sample_data/invoice_mismatch.csv \
  -F price_tolerance=0.05 \
  -F qty_tolerance=0 \
  -F line_total_tolerance=0.10 \
  -F total_tolerance=1.00
```
