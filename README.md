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

## Structură

```
solmeme/
├── config.py          toate butoanele care mișcă podeaua de cost
├── costs/
│   ├── amm.py         mecanica AMM produs-constant, drag față de preț observat
│   ├── cost_model.py  BreakEdge itemizat: variabil vs fix
│   └── floor_table.py grila de cost + optimizator de mărime
scripts/
└── cost_report.py     raportul de mai sus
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

## Stare

**Construit și testat (169 de teste):** modelul de cost, mecanica AMM, tabelul de
podea, optimizatorul de mărime, harnessul de căutare cu detecție de platou,
stratul de features cu blocare de lookahead, clienții de date, ecranul de
arhetipuri.

**Nu încă:** colectarea populației istorice, motorul de backtest, gate-urile de
validare. Vezi `docs/ROADMAP.md` — următorul pas și capcana de bias de
supraviețuire care ar invalida totul dacă e ratată.

**Nimic din acest repo nu a fost măsurat încă pe date reale de piață.** Cifrele
de mai sus sunt fie aritmetică pe modelul de cost, fie demonstrații pe date
sintetice cu răspuns cunoscut. Sunt etichetate ca atare peste tot, și rămân așa
până când populația istorică e colectată.

## Testare

```bash
python -m pytest -q          # 169 de teste
```

Cele care contează cel mai mult sunt adversariale:

| test | ce blochează |
|---|---|
| `test_naive_model_understates_real_drag` | modelul de cost naiv (17x subestimare) |
| `test_pure_noise_yields_no_viable_plateau` | descoperiri false din căutare |
| `test_planted_edge_is_recovered_as_a_plateau` | harnessul care ratează edge real |
| `test_isolated_spike_is_not_promoted` | overfit raportat ca descoperire |
| `test_future_creator_history_rejected` | lookahead pe cel mai predictiv feature |
| `test_blocked_status_overrides_good_arithmetic` | strategii imposibil de executat |
