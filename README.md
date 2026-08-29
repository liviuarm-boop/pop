# solmeme — sistem de căutare de edge pentru memecoins pe Solana

**Ce face:** caută regiunea din spațiul de parametri unde o strategie bate podeaua
de cost. **Ce NU face:** nu ia o teză și nu-ți spune „da/nu".

Diferența e esențială. Un backtest care validează teze îți întoarce un verdict —
de obicei negativ, pentru că majoritatea tezelor sunt sub pragul de cost. Un
sistem de căutare îți întoarce o **hartă**: unde e pozitiv, cât de larg e
intervalul, cât de departe a fost când n-a fost, și **ce pârghie** închide
diferența.

---

## Concluzia care contează, înainte de orice strategie

Rulează `python scripts/cost_report.py` și te uiți la un singur lucru: **BreakEdge**
— cât trebuie să câștige un trade, măsurat pe prețurile pe care le-ai văzut, doar
ca să ieși pe zero.

Pentru un cont de ~€500 (poziții de $27, execuție protejată, Raydium):

| adâncime pool | BreakEdge la $27 | mărime optimă | BreakEdge la optim |
|---|---|---|---|
| $5k (launch proaspăt) | ~360 bps | $19 | 353 bps |
| $25k | ~200 bps | $43 | 186 bps |
| $100k | ~175 bps | $85 | 118 bps |
| $500k | ~165 bps | $190 | 80 bps |
| $2M | ~165 bps | $381 | 65 bps |

Trei lucruri ies din tabelul ăsta, și toate trei sunt contra-intuitive:

### 1. BreakEdge e în formă de U. Există o mărime optimă.

Pozițiile mici sunt ucise de **costurile fixe** (priority fee, tip Jito, taxele
arse pe tranzacțiile care nu intră) — astea nu scad cu mărimea poziției, deci ca
procent explodează. Pozițiile mari sunt ucise de **propriul impact de preț**.
Între ele e un minim.

La $5 poziție într-un pool de $25k plătești **636 bps**. La $50 plătești **188 bps**.
Aceeași strategie, același semnal — de 3,4 ori mai puțin cerut de la piață, doar
din decizia de sizing.

### 2. Sniping-ul de launch-uri e sinucidere matematică la €500.

Profilul `sniper_aggressive` costă **$1,06 pe tranzacție** (priority fee mare, tip
mare, 35% rată de eșec → 1,54 încercări per fill). Pe o poziție de $27, un
round-trip de două tranzacții e **787 bps** doar din costuri fixe.

Profilul `patient` costă **$0,025 pe tranzacție**. Diferența între cea mai ieftină
și cea mai scumpă configurație pentru exact același trade este de **9–14x**.

Nu poți concura la viteză cu cineva care are infrastructură co-locată și un cont
de 100x cât al tău. Costul de a încerca îți mănâncă tot edge-ul înainte să ai
vreunul.

### 3. Pool-urile adânci sunt mai ieftine decât launch-urile proaspete.

Invers față de ce spune 99% din conținutul despre memecoins. La $27 poziție,
un pool de $2M îți dă un prag de 165 bps; unul de $5k îți dă 360 bps. Pool-ul
proaspăt are impact de preț mai mare *și* te forțează pe venue-uri mai scumpe
(curba pump.fun ia 1% per trade, față de 0,25% pe Raydium).

### 4. Forma payoff-ului contează mai mult decât rata de câștig.

Rata de câștig necesară doar ca să ieși pe zero, la $27 poziție, pool mediu:

| formă | win rate necesar |
|---|---|
| scalp (+15% / −10%) | **46,7%** |
| swing (+50% / −25%) | **35,6%** |
| runner (+300% / −40%) | **12,3%** |
| lottery (+1900% / −70%) | **3,6%** |

Scalping-ul cere să ai dreptate aproape jumătate din timp — pe memecoins, după
costuri, e o bătălie pierdută. O strategie de tip runner cere **12%**. Aici e
regiunea în care un cont mic are șanse reale, și de-asta căutarea de edge
trebuie orientată spre asimetrie, nu spre acuratețe.

---

## De ce backtest-urile pe memecoins mint

Modelul naiv de cost calculează „cumpăr și vând imediat înapoi în același pool".
Într-un AMM cu produs constant, propriul tău impact se anulează la round-trip, deci
răspunsul e ~2× comisionul. Pentru un pool de $25k și o poziție de $500 asta dă
**48 bps**.

Costul real, măsurat față de prețul pe care l-ai *văzut* când s-a declanșat
semnalul, e **833 bps**. O subestimare de **17x**.

Testul `test_naive_model_understates_real_drag` blochează exact această
proprietate, ca să nu se strecoare înapoi.

---

## Order flow pe perpetuals: indicator + bot

Aceeași disciplină a podelei de cost, aplicată altei piețe. `pine/` conține un
indicator de scalping pe order flow pentru TradingView, sintetizat din cele zece
indicatoare publice cele mai folosite; `flowbot/` conține jumătatea de execuție.

Diferența față de indicatoarele din care provine: toate zece sunt **afișaje**.
Niciunul nu calculează un stop, o țintă, un raport risc/câștig, sau dacă mișcarea
așteptată depășește măcar costul unui round-trip. Aici un semnal nu are voie să
existe fără toate acestea.

Trei lucruri pe care le adaugă:

1. **Poartă de regim.** Absorbția se tranzacționează doar în echilibru,
   continuarea doar în trend, iar sub podeaua de cost nu se tranzacționează
   nimic. Exact o familie de setup-uri e armată la un moment dat — amestecarea
   lor e motivul pentru care majoritatea acestor indicatoare dau banii înapoi.
2. **Podea de cost măsurată, nu presupusă.** Indicatorul lucrează cu o estimare,
   fiindcă Pine nu vede carnetul de ordine. Botul recalculează round-trip-ul pe
   cartea reală, la mărimea reală a poziției, și respinge tranzacția dacă nu mai
   rămâne nimic după costuri.
3. **Numai date reale.** Proxy-ul `volume × (close−low) / (high−low)`, singura
   sursă a șase din cele zece indicatoare, e date inventate: raportează o delta
   pozitivă convingătoare pe o bară în care fiecare tranzacție a fost o vânzare.
   Nu apare nicăieri în cod. Când nu există order flow real măsurabil, nu se
   emite niciun semnal.

Tabelul cu forme de payoff de mai sus se aplică și aici, doar cu alte numere:

```bash
python scripts/venue_report.py BTCUSDT --equity-usd 1000
```

Pe un perp lichid un round-trip costă ~9 bps (4,5 bps taker pe fiecare picior),
nu ~200. Rata de câștig necesară doar ca să ieși pe zero:

| formă | brut | după costuri |
|---|---|---|
| scalp strâns (+20 / −15 bps) | 42,9% | **68,8%** |
| scalp (+40 / −20 bps) | 33,3% | 48,4% |
| runner (+250 / −50 bps) | 16,7% | 19,7% |

Aceeași concluzie ca pe Solana, cu praguri mult mai blânde: forma payoff-ului
contează mai mult decât acuratețea, iar cu cât scalp-ul e mai strâns, cu atât
mai mult din el mănâncă round-trip-ul. De asta indicatorul refuză să emită
semnale când mișcarea așteptată nu trece de podea.

Instalare, alerte și limitări: `pine/README.md`.

---

## Structură

```
solmeme/
├── config.py          toate butoanele care mișcă podeaua de cost
├── costs/
│   ├── amm.py         mecanica AMM produs-constant, drag față de preț observat
│   ├── cost_model.py  BreakEdge itemizat: variabil vs fix
│   └── floor_table.py grila de cost + optimizator de mărime
scripts/
├── cost_report.py     raportul de mai sus
├── venue_report.py    podeaua de cost live pe un perp
└── build_pine.py      asamblează scripturile Pine din fragmente

pine/
├── src/               fragmente; core.pine e singura sursă a logicii
└── dist/              scripturile generate, de copiat în TradingView

flowbot/
├── schema.py          contractul de alertă, validat strict
├── venue.py           date publice live de la bursă (fără chei API)
├── costs.py           BreakEdge pe perp, calculat pe cartea reală
├── sizing.py          mărime din risc, plafonată de distanța până la lichidare
├── gate.py            decizia: merită tranzacția, acum, pe venue-ul ăsta
├── webhook.py         receptor de alerte: token, prospețime, idempotență
└── executor.py        doar PaperExecutor — nu plasează niciun ordin
```

## Rulare

```bash
pip install -r requirements.txt
python scripts/cost_report.py --equity-usd 540 --sol-price 200
python -m pytest -q
```

Toate pragurile se mișcă. Vezi ce se întâmplă cu un cont de $5.000:

```bash
python scripts/cost_report.py --equity-usd 5000
```

Partea de order flow:

```bash
python scripts/build_pine.py                   # generează pine/dist/*.pine
python scripts/venue_report.py BTCUSDT         # podeaua de cost live (are nevoie de rețea)
FLOWBOT_TOKEN=secret python -m flowbot.webhook # receptorul de alerte, pe hârtie
```

Testele care ating bursa reală sunt excluse implicit; `python -m pytest -m live`
le rulează pe ele și doar pe ele.

## Stare

Construit și testat: modelul de cost, mecanica AMM, tabelul de podea, optimizatorul
de mărime, indicatorul de order flow și scaffold-ul botului. 185 de teste.

Nu încă: ingestia de date on-chain, feature engineering, harnessul de căutare.
Botul nu plasează ordine — `executor.py` are doar `PaperExecutor`, iar conectarea
unui venue real e o schimbare separată și deliberată.
