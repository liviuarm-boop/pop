# Roadmap

Ordinea nu e negociabilă: fiecare pas există ca să facă pasul următor mai
ieftin sau ca să-l anuleze complet. Construcția scumpă începe doar când e
justificată de o măsurătoare, nu înainte.

---

## Făcut

### Podeaua de cost (`solmeme/costs/`)
BreakEdge itemizat, mecanica AMM cu drag față de prețul observat, grila de cost
peste mărime × lichiditate × venue × execuție, optimizator de mărime prin
căutare secțiunii de aur. 48 de teste.

**De ce primul:** orice rezultat de strategie se compară cu numărul ăsta. Fără
el, „strategia X face +3%" e o propoziție fără sens.

### Harnessul de căutare (`solmeme/search/`)
Corecție pentru multiple testing, intervale bootstrap, detecție de platou,
analiză de gap când nu trece nimic. Teste adversariale: zgomot pur → niciun
platou; edge plantat → recuperat.

**De ce al doilea:** fără el, primul rezultat pozitiv găsit ar fi fost crezut.

### Features (`solmeme/features/`)
23 de features în 6 familii, fiecare cu mecanismul declarat. Lookahead blocat
structural — snapshot-ul poartă timestamp-ul propriu și refuză orice observație
din viitor. Zero features derivate din traiectoria prețului, prin decizie.

### Clienți de date (`solmeme/data/sources/`)
DexScreener (discovery, lichiditate, flow), Jupiter (cost de execuție măsurat,
nu modelat), Helius (deținători, autorități de mint/freeze, istoric deployer).
Transport injectabil — toate testabile offline.

### Ecranul de arhetipuri (`solmeme/search/archetypes.py`)
Șapte moduri cunoscute de a face bani, fiecare prețuit contra propriei podele
de cost. Trei sunt moarte pe propria lor pretenție la €500. Unul e blocat
structural.

---

## Următorul pas: colectarea populației istorice

**Asta e piesa care lipsește și fără care nimic altceva nu contează.**

Ecranul de arhetipuri a scos la iveală tensiunea centrală: strategiile cu cea
mai bună economie sunt cele mai lente de confirmat prin tranzacționare. „Safety
-filtered survivor hold" are nevoie de 2.183 de observații — 1.092 de zile la
2 trade-uri pe zi.

Dar 2.183 de *observații* nu înseamnă 2.183 de *poziții*. Același filtru
aplicat pe populația istorică de tokenuri produce miile de observații într-o
după-amiază de colectare.

**Deci: măsoară filtrul pe istoric, apoi tranzacționează-l. Niciodată invers.**

### Ce trebuie colectat

Pentru fiecare token lansat într-o fereastră istorică — nu doar cele care au
supraviețuit, vezi mai jos:

| câmp | sursă | de ce |
|---|---|---|
| mint, pool, timestamp creare | DexScreener / Helius | ancora temporală |
| lichiditate, volum, buys/sells la T+5m, T+30m, T+1h | DexScreener | starea observabilă |
| deținători, top10 share la T+X | Helius `getTokenAccounts` | concentrare |
| autoritate mint/freeze | Helius `getAsset` | vectori de rug verificabili |
| LP ars/blocat | on-chain | siguranța lichidității |
| wallet creator + lansările lui anterioare | Helius tx | cel mai predictiv family |
| preț maxim atins după T | DexScreener/Birdeye | rezultatul |
| preț la T+24h, T+7d | idem | rezultatul |

### Capcana care va invalida totul dacă e ratată

**Bias de supraviețuire.** DexScreener listează pool-uri care există *acum*.
Tokenurile care au fost rug-uite și al căror pool a fost golit dispar din
listare. Dacă populația se construiește interogând ce e listat azi, rata de rug
măsurată va fi dramatic sub cea reală, și orice filtru va părea că funcționează.

Populația trebuie construită **înainte în timp**: pornind de la evenimentele de
creare de pool din istoricul on-chain, nu de la listările curente. Asta cere
Helius/Bitquery, nu DexScreener.

Un gate de validare pentru asta e obligatoriu înainte de orice măsurătoare —
la fel cum verificarea zero-sum a fost obligatorie în proiectul de
prediction-market înainte de orice rezultat.

---

## După aceea

### Motor de backtest conștient de cost
Replay pe evenimente, nu pe lumânări. Fiecare intrare trece prin modelul de
cost cu lichiditatea reală din momentul respectiv. Fără fill-uri la preț de mid.

### Gate-uri de validare (`solmeme/validate/`)
Prin analogie cu gate-urile din proiectul anterior, care au prins probleme
reale înainte să conteze:

1. **Gate de supraviețuire** — proporția de tokenuri moarte din populație
   trebuie să se potrivească cu rata de bază on-chain. Dacă e prea mică,
   populația e contaminată.
2. **Gate de lookahead** — fiecare snapshot trece prin `validate_no_lookahead`.
3. **Gate de reconciliere** — PnL-ul simulat pe un eșantion trebuie să se
   potrivească cu execuția reală măsurată prin cotații Jupiter.
4. **Gate de acoperire** — ferestre de timp cu date lipsă trebuie raportate,
   nu umplute tăcut.

### Validare a modelului de cost contra realității
`JupiterClient.liquidity_ladder` pe pool-uri live vs. `costs.floor_table`.
Ieftin, și validează întregul strat de cost. De făcut înainte să se creadă
vreun număr de BreakEdge în producție.

### Walk-forward
Split-uri IS / OOS / Holdout. Holdout-ul se citește **o singură dată**, la
final. Un holdout citit de două ori nu mai e holdout.

### Paper trading
Doar după ce harta arată un platou. Paper trading fără un platou identificat e
doar o metodă lentă de a genera zgomot.

---

## Ce nu se construiește, și de ce

**Arhitectură de execuție live.** Nu înainte ca harta să arate o regiune
viabilă. Principiul din proiectul anterior se aplică identic: infrastructura
scumpă se construiește când e justificată de o măsurătoare, nu în anticiparea
ei.

**Features din traiectoria prețului.** RSI, MACD, patternuri de lumânări pe un
token de două ore sunt zgomot cu un grafic atașat. Podeaua de cost e mult peste
ce ar putea livra.

**Bot de sniping.** Ecranul spune 1.254 bps podea la €500. Nu e o chestiune de
implementare bună sau proastă.

---

## Rezultatul zero e un rezultat

E complet posibil ca după colectarea populației și rularea căutării să nu existe
niciun platou. Podelele de cost sunt oneste și sunt mari.

Dar output-ul în cazul ăla nu e „nu merge nimic". E `gap_analysis()`: cât de
aproape a fost cea mai bună regiune, ce anume a blocat-o, și care pârghie
închide diferența. Diferența dintre „am pierdut timpul" și „știu acum că îmi
trebuie X" e exact asta.
