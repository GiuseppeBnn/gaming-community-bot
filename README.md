# 🎮 Gaming Community Bot

Un bot Telegram production-grade per community di videogiocatori: economia con
ledger, **XP & progressione** (trofei stile PlayStation, ranghi, tag cosmetici),
scommesse stile Twitch, **classifiche multiple**, **La Locanda** (negozio di
personalizzazioni + menù di consumabili da collezionare), onboarding interattivo,
quiz a premi con podio, un modulo di intrattenimento AI e una **dashboard admin a
bottoni**. Trofei, ranghi, cosmetici e consumabili sono **personalizzabili via CSV**
senza toccare il codice.

---

## Requisiti

- Python 3.12
- Docker & Docker Compose (per il deploy)
- Un bot Telegram (crealo con [@BotFather](https://t.me/BotFather))

---

## Avvio Rapido (5 minuti)

### 1. Clona il progetto

```bash
git clone <repo-url>
cd gaming-community-bot
```

### 2. Crea il file `.env`

```bash
cp .env.example .env
```

Modifica `.env` con un editor:

```env
BOT_TOKEN=1234567890:AAFxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
DB_URL=sqlite+aiosqlite:///./data/bot.db
GROUP_ID=-1001234567890
ADMIN_IDS=123456789
DAILY_REWARD_COINS=100
FSM_STORAGE=memory
```

> - `BOT_TOKEN` → da [@BotFather](https://t.me/BotFather) con `/newbot`.
> - `ADMIN_IDS` → il tuo ID da [@userinfobot](https://t.me/userinfobot).
> - `GROUP_ID` → l'ID del **supergruppo**, in forma **negativa `-100…`** (un ID positivo
>   rompe il riconoscimento admin via Telegram).

### 3. Avvio locale (senza Docker)

Il codice applicativo vive sotto `src/` (src-layout): si avvia con `python src/main.py`.

```bash
python3.12 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
mkdir -p data
python src/main.py
```

Output atteso:

```text
INFO - Tabelle DB pronte.
INFO - Catalogo badge caricato.
INFO - FSM storage: memory
INFO - Bot avviato — polling in corso.
```

### 4. Avvio con Docker

```bash
docker compose up --build         # build + avvio
docker compose up -d --build      # in background
docker compose logs -f bot        # log
docker compose down               # stop
```

Per usare l'immagine pubblicata da CI invece di buildare in locale, imposta
`BOT_IMAGE` (vedi sotto) e fai `docker compose pull`.

---

## Testing

```bash
pip install -r requirements-dev.txt

pytest                                   # tutta la suite
pytest --cov=src --cov-report=term-missing
pytest tests/unit/                       # solo unit (senza DB)
pytest tests/integration/                # solo integration (SQLite in-memory)

ruff check src/                          # lint (gate CI)
mypy                                     # type check (gate CI)
```

I test non richiedono token Telegram reali né un server in esecuzione: le env vars
necessarie sono impostate da `tests/conftest.py`, e `pyproject.toml` espone `src/`
al path di import (`pythonpath = ["src"]`).

La coverage ha un **ratchet**: `fail_under = 99` in `pyproject.toml`. Si alza, non si abbassa.

### Test su PostgreSQL reale (opzionali, marker `pg`)

Una ventina di test richiede un Postgres vero, perché due cose non sono esprimibili su SQLite:
`SELECT ... FOR UPDATE` è un no-op, e l'engine in-memory dà a ogni sessione la stessa connessione
(quindi la stessa transazione), rendendo impossibile scrivere una gara a due sessioni. Coprono le
migrazioni DDL — che girano in produzione a ogni deploy — e la concorrenza sul path denaro.

**Senza `TEST_PG_URL` questi test si skippano**, quindi il run normale non richiede Docker.

```bash
docker run -d --name gcb-pg-test -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=postgres \
  -e POSTGRES_DB=gamingbot_test -p 5433:5432 postgres:16-alpine
export TEST_PG_URL="postgresql+asyncpg://postgres:postgres@localhost:5433/gamingbot_test"
pytest -m pg -rxX
```

> ⚠️ Il fixture ricrea lo schema da zero (`drop_all`): punta `TEST_PG_URL` **solo** a un database
> usa-e-getta. Rifiuta qualsiasi nome che non finisca in `_test`, perché quello del compose si
> chiama `gamingbot` — a un carattere di distanza.

Queste gare sono nate come `xfail(strict=True)`, una per ogni difetto di concorrenza misurato sul
path denaro. Sono state corrette una alla volta e **oggi sono tutte verdi**: ognuna è la guardia di
regressione del proprio sito. Se una torna rossa, una decisione sul denaro è tornata in Python
invece che in SQL — vedi la regola 22 di `STEERING.md`.

---

## CI/CD (GitHub Actions)

Tre workflow in `.github/workflows/`:

| Workflow | Trigger | Cosa fa |
| --- | --- | --- |
| **`tests.yml`** | ogni `push` e `pull_request` (tutti i branch) | suite completa con coverage (+ un service **`postgres:16-alpine`** per i test `pg`), poi **`ruff`** e **`mypy`** come gate. È anche `workflow_call` (riusabile). |
| **`docker-image.yml`** | `push` che tocca `src/**`, `requirements.txt`, `Dockerfile` | **prima** esegue i test (gate), **poi** builda e pubblica l'immagine su **GHCR**. |
| **`compose-artifact.yml`** | `push` che tocca `docker-compose.yml` | valida il compose e lo pubblica come **artifact** (con `.env.example`) — nessuna immagine. |

In pratica: **ogni modifica al sorgente → nuova immagine GHCR** (solo se i test passano),
**ogni modifica al compose → solo un artefatto compose**, e **il sorgente passa sempre i
test a ogni push**.

**Usare l'immagine pubblicata:**

```bash
docker pull ghcr.io/<owner>/gaming-community-bot:latest
# oppure nel .env:  BOT_IMAGE=ghcr.io/<owner>/gaming-community-bot:latest
docker compose pull && docker compose up -d
```

Tag immagine: `latest` (solo sul branch di default), nome del branch e SHA breve.
L'immagine è **multi-arch** (`linux/amd64` + `linux/arm64`): Docker tira automaticamente la
variante giusta per la tua macchina (incluse Apple Silicon e i server ARM).

**Auto-update (Watchtower):** il compose include un servizio `watchtower` che ogni
**10 min** controlla se il tag in esecuzione (`BOT_IMAGE`, es. `…:latest-test`) punta a
un **digest** nuovo nel registry. Se sì → pull, stop graceful del bot, ricreazione con la
stessa config, restart, e **rimozione della vecchia immagine** (`--cleanup` → niente
accumulo di versioni). Aggiorna **solo** il `bot` (scope via label
`com.centurylinklabs.watchtower.enable=true`); db/redis restano intatti.

- **Auth:** il package GHCR è **pubblico** → nessuna credenziale necessaria. (Se lo rendi
  privato, monta `~/.docker/config.json:/config.json:ro` nel servizio `watchtower` dopo un
  `docker login ghcr.io` sull'host.)
- **Rollback manuale:** punta `BOT_IMAGE` al tag immutabile precedente
  (`…:sha-XXXXXXX-test`) e `docker compose up -d`.
- **Intervallo:** `WATCHTOWER_POLL_INTERVAL` (secondi) nel compose.

---

## Comandi del Bot

### Utenti

| Comando | Descrizione |
| --- | --- |
| `/start` | Onboarding (primo accesso) o menu principale; gestisce i deep-link |
| `/profilo` · `/saldo` · `/storico` | Profilo, saldo, cronologia movimenti |
| `/daily` | Premio giornaliero: si azzera a **mezzanotte locale**, con un gap minimo di 6h dall'ultima riscossione |
| `/trasferisci @user importo` | Trasferisci CoInn |
| `/scommesse` · `/crea_scommessa` | Vedi/crea scommesse |
| `/traguardi` · `/catalogo_badge` | I tuoi trofei (per rarità) + rango / catalogo |
| `/classifiche` | Classifiche complete: 💰 ricchezza · ⚡ XP · 🏆 trofei (switcher inline, pagine se necessarie) |
| `/locanda` (alias `/negozio`) | 🍺 La Locanda: tag cosmetici + 🍖 menù di consumabili (riempiono la 🎒 dispensa e sbloccano trofei) |
| `/offri` (in reply nel gruppo) | 🎁 Compra o regala una scorta a un amico, con scelta e conferma private |
| `/trivianerd` (gioco) | Partecipa a Trivia Nerd in chat privata |
| `/aldusgame` | Stato e gioco per tutti, admin inclusi. Con argomenti, nel gruppo, domanda o tentativo |
| `/d20` | Tira un d20: Alduino risponde soltanto con un numero da 1 a 20 |
| AI (in gruppo, in reply): `/maestro` `/complotto` `/difendi` `/accusa` `/drama` `/dialetto` `/insulta` | Intrattenimento AI |
| `/alduino <messaggio>` | Parla con Alduino; dopo la prima risposta basta rispondere direttamente ai suoi messaggi |

### Admin (`ADMIN_IDS` **o** creator/admin del gruppo `GROUP_ID`)

| Comando | Descrizione |
| --- | --- |
| **`/admin`** | **Dashboard a bottoni** (stats, classifica, audit, 🎬 eventi, utenti, economia) |
| `/credita` · `/addebita` · `/setsaldo` · `/airdrop` · `/saldo_di` | Valuta |
| `/dai_xp` · `/set_xp` | Assegna / imposta gli XP di un utente (gestione XP solo admin) |
| `/ban` · `/sban` · `/kick` · `/mute [10m]` · `/unmute` | Moderazione (reply o @user/ID) |
| `/warn [motivo]` · `/warns` · `/unwarn` | Warn/strike (auto mute/ban a soglia) |
| `/info` · `/cerca` · `/classifica` · `/stats` · `/audit` · `/lista_ranghi` | Info & dossier |
| `/crea_trivianerd` · `/trivianerd` · `/avvia_trivianerd <id>` · `/chiudi_trivianerd <id>` | Trivia Nerd |
| `/gestisci_scommesse` · `/sondaggio` · `/programma` · `/programmati` | Scommesse, sondaggi, scheduling |
| `/eventi` | Hub privato: crea, gestisce, avvia subito o programma gli eventi disponibili |
| `/gestisci_aldusgame` | Gestione privata delle partite di Alduino; `/aldusgame` rimane dedicato al gioco anche per gli admin |
| `/immagine <descrizione>` | Solo con `TELEPHONE_ENABLED=true`: test admin del generatore, 1–150 caratteri, senza creare eventi; accetta anche `/Immagine` |

> Gli admin possono usare le azioni disponibili da **`/admin` con i soli bottoni**, senza digitare comandi.

### Moderazione delegata (pilota)

Con `MODERATION_PILOT=off`, `EXTERNAL_MODERATION=false` è il default. Con `true` Alduino ignora nel gruppo
`/ban`, `/sban`, `/kick`, `/mute`, `/unmute`, `/warn` e `/unwarn`. Risponde con
un avviso solo se usati in privato. Blocca i relativi pulsanti già inviati e annulla i
wizard di mute/warn al successivo input. I nuovi menu omettono le azioni
bloccate. `/warns` consulta in privato lo storico locale dei warn ancora attivi.
I ban e gli sban fatti tramite Telegram continuano a sincronizzare il ban locale.
La delega vale per **tutta l'istanza**, comprese altre chat e DM. Se l'istanza
modera più gruppi, rinviare l'attivazione fino alla separazione dell'ambito.

#### Moderazione integrata (solo pilota)

**Guida rapida per gli admin**

Scrivi `/guidamod` in privato ad Alduino per vedere i passaggi e aprire la coda.

1. In privato tocca **Prendi in carico** nell’avviso oppure vai su
   **/admin → 🛡 Moderazione → Da prendere → Prendi #…**. Le urgenze sono in alto.
2. Controlla **Apri originale** o **Dettagli riservati**. Se sei coinvolto,
   usa **Cedi il caso**. Ritrovi le tue pratiche in **Miei**.
3. Per chiedere informazioni usa **Rispondi → Chiedi dettagli → Invia**.
   Scegli il contributo solo se ce n’è più di uno disponibile. **Riformula con IA**
   appare sull’anteprima quando il modello è configurato.
4. Tocca **Chiudi** e scegli l’esito. Alduino lo comunica in privato a chi
   ha segnalato. Per aggiungere una bozza usa **Rispondi → Esito** e scegli
   l’esito sotto l’anteprima. **Prendi prossimo** apre la pratica indicata.

**Colleghi** mostra solo lo stato delle pratiche altrui. **Chiusi** elenca le
chiusure degli ultimi sette giorni, dalle più recenti. Se un invio è fallito,
**Riprova consegna esito** raggiunge solo i destinatari ancora da servire.
Se la consegna è incerta, verifica prima di intervenire.

**Configurazione**

I nuovi flag sono disattivati per default. `MODERATION_PILOT=off` mantiene la
delega precedente; `inbox` abilita segnalazioni e coda privata; `assisted`
aggiunge gli interventi dal caso solo con `EXTERNAL_MODERATION=false`. In
entrambe le modalità pilota i comandi e wizard disciplinari storici sono
bloccati. `EXTERNAL_MODERATION=true` blocca anche gli interventi dal caso.

Configurazione di esempio per **test**, da applicare soltanto dopo autorizzazione
del rilascio, su un unico supergruppo e con account separati.

```dotenv
MODERATION_PILOT=inbox
EXTERNAL_MODERATION=true
MODERATOR_IDS=111111111,222222222
MODERATION_CONTACT_URL=https://t.me/NomeStaff?direct
MODERATION_AI_MODEL=
ALDUINO_CAPTURE_GROUP_CONTEXT=false
```

- Il CSV degli incaricati è ordinato (referente, sostituto). Serve anche il ruolo
  admin corrente nel gruppo; `ADMIN_IDS` e la proprietà del gruppo da soli
  non danno accesso alle pratiche. Gli admin Telegram mantengono i consueti
  strumenti gestionali. Tenere la persona da proteggere fuori da
  `MODERATOR_IDS` e dalla casella umana, anche se resta proprietaria del
  gruppo o in `ADMIN_IDS`. Gli alert tecnici generali restano operativi.
- Entrambi gli incaricati devono avviare il bot. Il membro può usare
  `/segnala` in DM, anche senza onboarding giochi. Il tocco urgente registra
  subito il caso; il sostituto viene avvisato dopo cinque minuti senza presa.
  La ricevuta distingue registrazione, consegna a Telegram, presa e chiusura.
  La consegna può fallire o, dopo un crash, duplicare un avviso.
- In assisted, lasciare ad Alduino solo i diritti di eliminare messaggi
  e limitare utenti. Aprire l'originale e toccare **Ho verificato l’originale**.
  Confermare entro 60 secondi il warn senza escalation, il mute di un'ora,
  la cancellazione del singolo messaggio o la richiesta di ban.
- **Ban** richiede due moderatori abilitati. Avvisare un collega di aprire
  `/guidamod` → **Apri coda → Colleghi → Valuta ban**, controllare
  l'originale e confermare entro 5 minuti. Nel supergruppo il ban rimuove
  anche i messaggi del membro. Lo sblocco non li ripristina.
- Tutto lo staff insieme può tentare 3 interventi al minuto e 10 all'ora,
  incluso un solo ban all'ora. Anche errori Telegram e timeout consumano
  la quota. Verificare gli esiti incerti e revocare mute o ban su Telegram.
  Rettificare il singolo warn dalla pratica. I riavvii invalidano le conferme,
  conservando limiti, pratiche e operazioni da verificare.
- Solo in assisted effettivo, un indice RAM di ID autore/messaggio dura al
  massimo 60 minuti (4.096 voci); gli ingressi recenti sono temporanei
  (1.024 voci). Nessun testo nell'indice, nessuna query o chiamata IA per
  costruirlo. Un messaggio precedente all'attivazione, scaduto, inoltrato
  o ricevuto prima di un riavvio può non avere autore verificabile:
  in quel caso esaminare il caso e usare eventualmente Telegram nativo.
  La migrazione del gruppo invalida l'accesso alle pratiche del vecchio ID
  e le relative azioni; la pulizia dei riferimenti continua.
- Le descrizioni sono riferimenti a messaggi DM, max 500 caratteri.
  L'ultimo dettaglio sostituisce il riferimento precedente. Si copiano
  su richiesta dell'incaricato con protezione Telegram; le copie controllabili
  sono rimosse best effort. Il ritiro rimuove il contributo personale. Le
  pratiche chiuse scadono dopo 7 giorni; le aperte vengono sollecitate dopo 7
  giorni e perdono i riferimenti personali a 30 giorni (un esito incerto
  richiede i dati minimi per la riconciliazione). Warn e audit effettivi
  conservano lo storico amministrativo consueto. Telegram, screenshot,
  notifiche, archivio e backup infrastrutturali hanno limiti propri.
- Le due tabelle private sono escluse da `/esporta`, dall'intestazione e
  dall'import del dump logico ordinario. Il replace è bloccato se esistono
  pratiche private; la coda sopravvive al riavvio con lo stesso DB. Prima di
  usare dati reali verificare cifratura a riposo e chiavi, accessi DB, backup,
  archivio Telethon e informativa. Gli amministratori infrastrutturali
  possono accedere al DB.
- L'assistente IA è facoltativo, solo bozze generiche da scopi predefiniti.
  Impostare esplicitamente `MODERATION_AI_MODEL` solo dopo aver verificato
  ZDR only nel guardrail/account OpenRouter, prezzo e rotta. Il gateway usa
  una sola route, ZDR, raccolta dati deny, fallback provider spento, budget
  esistente. Nessun testo delle segnalazioni, dati di casi o memoria nei
  prompt. I testi locali restano disponibili in caso di guasto. Le bozze
  pubbliche sono da copiare manualmente.

#### Passaggio Group Help → Alduino

Nel gruppo di prova, con Group Help unico moderatore esterno, creare il
comando personalizzato (sostituire i segnaposto senza @).

```text
/personal assistenza Scrivi in privato alla moderazione. Per un'urgenza puoi contattare direttamente lo staff.
{[Segnala in privato - https://t.me/NOME_BOT?start=segnala]}
{[Contesta una rimozione - https://t.me/NOME_BOT?start=ricorso]}
{[Contatto urgente - https://t.me/NOME_CANALE?direct]}
```

Replicare i tre link nel benvenuto se supportato e nel messaggio fissato,
indipendente dai bot. Verificare su telefono e desktop. Disabilitare gli
avvisi globali `@admin` con copie, le azioni sovrapposte di warn/mute/ban e
il captcha nel primo collaudo; dove possibile lasciare a Group Help solo
la cancellazione. Un ricorso è la dichiarazione di un utente. Alduino non
legge il LOG di Group Help. I ricorsi chiusi come filtro da rivedere
compaiono nel conteggio settimanale della coda.

**Collaudo Telegram da eseguire su test.**

1. Annotare revisione, gruppo, permessi, configurazione e tag di ritorno.
   Provare il contatto umano con Alduino assente, ricezione entro 60 s,
   risposta entro 5 min, nessuna copia all'escluso.
2. Avviare il pilota inbox con la configurazione precedente; in Compose
   ricreare il servizio bot con la nuova env (restart da solo non basta).
   Verificare link, ricorso, messaggio sparito, urgenza senza testo,
   tre contributi sullo stesso link, assegnazione concorrente, referente
   irraggiungibile, revoca immediata di privilegi e ritiro.
3. Provare singolarmente antispam e antiflood Group Help come sotto, inclusi
   7/8/9 messaggi in 10 s, album, link leciti e traffico di gioco.
4. Solo eliminati i percorsi sovrapposti, passare ad assisted con
   `EXTERNAL_MODERATION=false`. Usare post e account sacrificabili,
   post vecchio e nuovo, conferma scaduta, warn, mute, ban, revoca nativa,
   riconciliazione e persona esclusa. Verificare le reali autorizzazioni.
5. Con dati sintetici verificare il suggerimento ingressi. Il proprietario
   può usare Info gruppo → Modifica → Tipo di gruppo → Chi può inviare
   messaggi → Solo i membri → Approva i nuovi membri. Controllare anche
   gli inviti alternativi e riesaminare entro 24 ore.
6. Facoltativamente abilitare un modello per le bozze dopo il collaudo
   senza IA. Osservare sette giorni di conteggi aggregati e tempi di presa.

**Rollback del pilota integrato.** Passare prima a inbox, delega attiva e modello
vuoto; verificare pratiche aperte ed esiti incerti. Per tornare off mantenere
delega e contatto umano. Prima di riabilitare i comandi storici spegnere le
azioni sovrapposte Group Help e controllare i warn accumulati, perché le soglie
storiche si riattivano. Non azzerare il DB.

#### Configurazione manuale a cura dello staff

1. Annotare permessi e filtri attuali. Verificare che Rose e gli altri bot ausiliari
   siano inattivi come moderatori. Durante il passaggio usare le azioni native
   Telegram per richiami, rimozioni, mute, ban e revoche. Evitare i comandi
   condivisi `/warn` e `/ban`. Mantenere Alduino amministratore del gruppo per
   ricevere gli update `chat_member` e sincronizzare i ban nativi.
2. In un canale di assistenza separato dal LOG, aprire **Impostazioni → Messaggi
   diretti** e abilitarli gratuitamente. Affidare la gestione a un referente e a
   un sostituto. Verificare chi può leggere la casella, incluso il proprietario.
   Se la persona protetta riceve le segnalazioni, scegliere un canale gestito da
   altri o il contatto diretto del moderatore. Nessun bot deve poter leggere la
   casella. Provare il link `https://t.me/<username_canale>?direct` con lo username
   reale, da un account ordinario su telefono e desktop.
3. Fissare questo messaggio nel gruppo, collegando «Scrivi in privato» al link
   verificato o al contatto diretto scelto.

   > **Hai bisogno di aiuto?** Scrivi in privato alla moderazione. Basta il link al
   > messaggio, se disponibile. Per un pericolo immediato scrivi URGENTE. Puoi
   > chiedere di ricevere solo l'esito, senza citazioni.

   Se il messaggio è sparito, è sufficiente indicare ora e argomento approssimativi.
   Il referente conferma la presa in carico nella conversazione privata. Durante
   il turno il sostituto controlla le urgenze senza risposta dopo 5 minuti.
   Evitare inoltri automatici e rimuovere le copie controllabili entro 7 giorni
   dalla chiusura del caso. Prima del lancio, con Alduino assente dal gruppo di prova
   e provider indisponibile, inviare una segnalazione sintetica. Verificare ricezione
   entro 60 secondi, nessuna copia all'escluso e risposta umana entro 5 minuti.
   In caso di insuccesso correggere i destinatari o passare al contatto diretto.
4. In Group Help, unico moderatore esterno, aprire `/impostazioni` → **Antispam**
   e **Antiflood**. Verificare che Group Help abbia il permesso di cancellare
   messaggi. Scegliere solo cancellazioni mirate di spam/flood, disattivando
   ogni regola che preveda anche warn, mute, kick o ban. Lasciare spenti captcha,
   blacklist automatica, warn automatici e filtri aggressivi sovrapposti. Nel gruppo
   di test provare 8 messaggi in 10 secondi per autore, se supportato. Il volume
   ordinario ipotizzato di 40 messaggi al minuto è complessivo. Provare 7, 8, 9
   messaggi, un album, link consentiti e un invito spam. Regolare o spegnere i filtri
   che cancellano contenuti leciti. Per un raid usare temporaneamente le approvazioni
   native Telegram. Verificare voci, permessi e tempi di conservazione esterni nel
   client prima del lancio.
5. Tenere `@admin` fuori dal percorso urgente. Testarlo solo con destinatari
   selezionati e dati inventati. Un eventuale LOG di prova serve a osservare report,
   warn, spam eliminato e post ignoti. Non importare i contenuti in Alduino e
   rimuovere il LOG temporaneo a fine collaudo.

Riferimenti operativi per il collaudo dello staff.
[Messaggi diretti Telegram](https://telegram.org/blog/direct-to-channel-trim-voice-and-more) ·
[Link diretti](https://core.telegram.org/api/links#monoforum-links) ·
[Guida Group Help](https://telegra.ph/Guida-alluso-di-GroupHelp-08-18) ·
[Notifiche selettive](https://t.me/s/GroupHelp?q=%231dicembre) ·
[Conservazione dati Group Help](https://grouphelp.me/privacy).

#### Attivazione e rollback della sola delega (pilota off)

- Dopo il collaudo della casella privata, registrare i valori precedenti dei flag e
  impostare sull'istanza pilota `EXTERNAL_MODERATION=true`. Si consiglia anche
  `ALDUINO_CAPTURE_GROUP_CONTEXT=false` per ridurre la memoria ambientale di
  Alduino. Riavviare l'istanza con la configurazione aggiornata.
- Verificare menu, vecchi pulsanti, wizard già aperti, comandi in gruppo e DM,
  `/warns` privato, ban/sban nativi, crediti e XP. Abilitare poi i filtri esterni
  uno alla volta. Osservare 7 giorni, registrando solo conteggi di falsi positivi,
  segnalazioni perse, doppie azioni e ritardi.
- Per il rollback, spegnere prima le azioni sovrapposte di Group Help, verificare
  ban e warn pendenti, quindi ripristinare `EXTERNAL_MODERATION=false` (o il valore
  precedente) e riavviare. Ripristinare il flag del contesto al valore precedente
  se desiderato. Lasciare attivo il contatto privato.

Con il contesto ambientale spento Alduino smette di registrare e consultare il
transcript del gruppo, comprese le righe già salvate. La consapevolezza della
conversazione circostante si riduce. Citazioni esplicite, cronologia dei rami e
dati live continuano a funzionare. I dati già salvati restano nel DB. Backup,
archivio Telethon e conservazione dei rami richiedono una verifica separata.
Il gestore globale degli errori, la cattura del contesto, le callback non gestite
e gli errori DB delle risposte di Alduino omettono contenuti e identificativi
personali dai log e dagli alert. Gli altri log applicativi richiedono una verifica
separata. Il contatto umano resta disponibile anche se Alduino è offline.

**Verifiche automatiche** (offline): `tests/integration/test_moderation_traffic.py`
simula 2.400 update ordinari con memoria accesa e spenta, flood, duplicati,
provider indisponibile e cicli dei job. Controlla chiamate IA, budget, trasporto,
assenza di sanzioni e funzionamento di `/alduino` esplicito. I test admin e privacy
coprono comandi e callback obsolete, FSM, ban nativi, economia, XP e log/alert.
Il collaudo Telegram e Group Help descritto sopra richiede account e permessi
reali e resta a cura dello staff. La coda integrata usa le segnalazioni private.
I log di Group Help restano separati.

### Alduino conversazionale

`/alduino`, comandi comici e giochi usano **solo OpenRouter**, con corsie per compito:

| Uso | Modello | Thinking |
| --- | --- | --- |
| `/maestro`, `/drama`, `/insulta` | Ling 3.0 Flash | disabilitato |
| `/complotto`, `/difendi`, `/accusa`, `/dialetto` | GLM 5.3 Flash | low |
| Chat Alduino e reply | GLM 5.3 Flash | high, allowance 2048 |
| Gioco segreto | GLM 5.3 Flash | low |
| Giudice Guess/Sound | GPT-OSS 120B | low |

Ogni utilizzo AI rientra nel budget persistente. Nessun tentativo gratuito.
Cooldown condiviso per utente: **10 secondi**, admin esenti.
Dopo la prima risposta non serve ripetere il comando:
una normale risposta Telegram a una risposta conversazionale di Alduino continua
il ramo corretto. Anche le risposte riuscite ai comandi fun (`/drama`, `/maestro`,
`/complotto`, `/difendi`, `/accusa`, `/dialetto`, `/insulta`) possono iniziare una chat.
Risultati quiz, schede evento, classifiche e notifiche non attivano Alduino: per
parlarne con lui usa `/alduino` in reply. Il riconoscimento usa gli ID salvati nel
DB, non il contenuto del testo. In assenza di registrazione o con DB non disponibile
il reply automatico è ignorato senza consumare cooldown né chiamare l'AI; il comando
esplicito resta disponibile. Le risposte fun anteriori a questo aggiornamento non
sono registrate: per quelle serve `/alduino`.

Alduino ora capisce anche ciò che si stava dicendo nel gruppo: combina il ramo dei
reply, gli ultimi messaggi ordinari, il catalogo dei comandi e gli eventi realmente
aperti/in programma. Non spedisce l'archivio intero solo perché un modello accetta
1M token: il rolling context è configurabile e limitato per righe e caratteri, così
rumore, latenza e costo restano bassi. Il transcript locale viene potato
automaticamente; al provider arrivano nomi visualizzati e testo, non i Telegram ID.

Il ramo dei reply, i dati live e il transcript ambientale viaggiano su OpenRouter:
la chat forza `zdr=true` e `data_collection=deny`. La memoria locale continua anche
i rami salvati in passato con Gemini/Groq: nessun upstream interaction ID è necessario.
Chat e fun hanno una deadline di 30 s e un solo tentativo applicativo, con circuit
breaker per workload/modello (60 s per guasti temporanei, 15 minuti per 400/401/403/404).
OpenRouter può cambiare endpoint dello stesso modello, ma sempre entro privacy,
schema e prezzi massimi. Nessun retry applicativo dopo timeout ambiguo.
Il ledger salva solo modello/token/costo, mai prompt o risposte. Ogni chiamata,
giudici inclusi, prenota il costo massimo prima della rete; il cap è fail-closed.

GLM 5.3 Flash ha thinking obbligatorio: `high` e allowance 2048 solo per la chat,
`low` e allowance 1024 per il resto. Il totale risposta + allowance è prenotato
prima della rete, inclusi i token di thinking; l'output pubblico rimane corto.
Il modello leggero non riceve allowance né thinking. Nessun ritardo artificiale.
Il confronto sintetico e i suoi limiti sono in [profili AI](docs/ai-workload-profiles-2026-11-11.md).
Non mescolare GLM e modelli non-thinking nella stessa lista OpenRouter.
Per GLM usiamo il routing adattivo costo/uptime di OpenRouter, senza preferenza
esplicita per la latenza e sempre entro gli stessi tetti di prezzo, budget e
privacy. La corsia JSON resta su un
solo modello e senza retry nascosti tra provider.
Cronologia e dossier vengono prima dei dati più variabili, senza ridurre le
finestre di contesto, per favorire la cache implicita dei prefissi degli endpoint
compatibili. Nessuna sessione esplicita forza l'affinità verso un endpoint e nessuna
risposta viene riciclata. Cache hit e risparmio dipendono dal provider e si misurano
nei `cached_tokens` del ledger; la prenotazione resta sempre conservativa.
Il catalogo autorevole dei comandi nel prompt omette solo la ripetizione della
sintassi senza argomenti: nomi, sintassi con parametri, alias e manuali completi
restano disponibili. Le schermate `/comandi` e `/spiega_comando` sono invariate.
I vecchi selettori di provider (`auto`, `groq`, `gemini`) e le catene nel `.env`
vengono riconosciuti e scartati per compatibilità, senza riattivare i gratuiti. Le vecchie chiavi non vengono cancellate.
Gli adapter gratuiti restano disponibili solo negli harness offline esplicitamente
invocati, non dagli handler o dal factory runtime.

Per il confronto reale in locale o sulla macchina **di test**, lo script seguente
prova gli otto prompt effettivi con dati sintetici, senza leggere chat o inviare
messaggi Telegram. Richiede chiave OpenRouter e DB di test: il costo massimo stimato
deve rientrare in 0,02 USD **prima** di qualunque richiesta; restano attivi anche i
cap mensili. Pubblica gli output per valutarne tono, lunghezza e latenza.

```bash
python scripts/eval_text_ai.py --provider openrouter --allow-paid-openrouter --max-cost-usd 0.02
# Baseline gratuito sugli stessi prompt:
python scripts/eval_text_ai.py --provider groq
```

Per ricevere i messaggi ordinari devi disattivare la privacy del bot da BotFather:
`/setprivacy` → scegli il bot → **Disable**. Se Telegram non applica il cambio a un
gruppo esistente, rimuovi e riaggiungi il bot. Senza questo passaggio Alduino continua
a funzionare, ma vede solo comandi, mention e reply che Telegram gli consegna.

### Modelli e alert (aggiornamento novembre 2026)

Modelli, costi verificati, limiti dello scan e migrazione:
[OpenRouter-only](docs/openrouter-only-2026-11-11.md).
Il giudice strict resta `openai/gpt-oss-120b`, selezionabile con
`OPENROUTER_JUDGE_MODEL`. Thinking `low`, schema enum strict senza testo libero, 32 token
risposta più allowance di reasoning (default 1024), prenotati prima della rete.
Giudizi non verificabili non consumano tentativi veri; non si ritenta sul provider gratuito.

I 503 indicano indisponibilità del provider: un fallback riuscito resta nei log
INFO, mentre l'esaurimento della route produce un WARNING. I 400/401/403/404
aprono il circuit breaker testuale per 15 minuti, i guasti temporanei per 60 s.
I reset brevi del polling Telegram restano nei log senza duplicare i DM; se una
sequenza di errori di rete dura almeno 60 s arriva l'alert. Autenticazione,
conflitti e gli altri errori mantengono gli alert immediati.

### Trivia Nerd — quiz a premi

Creazione guidata (`/crea_trivianerd` o dall'hub **🎬 Eventi**) con tasti **« Indietro »**, premi
**personalizzabili** per 1°/2°/3°, un **premio di consolazione a scendere** con **minimo
garantito** per *tutti* i finisher, e una schermata di riepilogo prima di pubblicare. Si
gioca in chat privata; alla chiusura viene pubblicata la **classifica completa**
dei finisher con i premi, non solo i primi dieci. Anche Guess/Sound mostrano tutti
i classificati; testi lunghi vengono suddivisi senza escludere partecipanti.

Le domande usano i **quiz nativi Telegram**, anche nella prova admin: risposte
leggibili fino a **100 caratteri**, spiegazione e timer nativo opzionale. Una sola
risposta, non modificabile; classifica e premi rimangono quelli del bot. Riaprire
il link riprende il sondaggio corrente senza azzerare il tempo. Le associazioni
sondaggio/giocatore e le scadenze sono persistenti; lo scheduler recupera i timeout
anche dopo un riavvio. Nessuna chiamata AI o costo aggiuntivo.

Il comando pubblico è `/trivianerd`; gli admin usano anche `/crea_trivianerd`,
`/avvia_trivianerd <id>` e `/chiudi_trivianerd <id>`. Menu e manuale usano gli stessi
nomi. Gli inviti nuovi usano `trivianerd_<id>`, `create_trivianerd` e
`manage_trivianerd`; i precedenti link `quiz_<id>`, `create_quiz` e `manage_quiz`
restano validi. Tabelle, task `quiz`, callback, stati FSM, timer e premi non cambiano.

I quiz sono **oggetti persistenti**: dall'hub Eventi si toccano per aprirne la **scheda info**
(non si avviano con un tap) e da lì si sceglie **Avvia · Programma · Chiudi · Riproponi · Elimina**,
sempre **con conferma**. Un quiz concluso resta come archivio finché non lo elimini, e «Riproponi»
lo azzera per rigiocarlo.

### Guess The Game & Sound Quest

Variante facoltativa su test: **[Fuori campo](docs/fuori-campo.md)**. Invece dello screenshot
intero si parte da un dettaglio e si scelgono fino a due riquadri confinanti. Non cambia
il Guess classico né Sound Quest. Disattivata per default.

Due giochi «indovina», creati e gestiti solo dagli admin dall'hub **🎬 Eventi**. La creazione
chiede **tre cose** — titolo, media (**foto** per Guess The Game, **audio** per Sound Quest) e
risposta corretta — poi mostra una **scheda** con tutto il resto già compilato: tentativi,
tempo, chiusura automatica, suggerimenti e premi. Tocchi un campo, lo cambi, torni alla scheda.
Il round si avvia subito o si programma, come i quiz.

I **suggerimenti** si aggiungono senza scrivere niente di tecnico: `➕ Aggiungi`, scrivi il
testo, e scegli con un tocco dopo quanti tentativi deve arrivare. I numeri già usati non
vengono nemmeno proposti. Se poi abbassi i tentativi, i suggerimenti che nessuno vedrebbe più
vengono tolti e il bot te lo dice.

Nel gruppo arriva **solo l'invito**: l'immagine e l'audio non si postano lì, altrimenti la
soluzione si discute in chat e giocare in privato non vuol più dire niente. Si rivelano col
**podio** alla chiusura, insieme alla risposta. Vince chi ci arriva in **meno tentativi**; a
parità conta il tempo.

Le risposte sono **libere** e le giudica l'AI, quindi «GTA SA» vale «Grand Theft Auto: San
Andreas» — ma la **serie da sola non basta**: «GTA» o «GTA Vice City» per «GTA San Andreas»
ricevono «Saga corretta!», senza vittoria né rivelare il capitolo. Il tentativo conta
normalmente; nessuna chiamata AI aggiuntiva. In
creazione puoi aggiungere grafie sempre accettate: sono la rete di sicurezza se l'AI non
risponde, perché quelle vengono riconosciute **senza** interpellarla.

Puoi seguire il link di un'altra attività senza prima uscire dal vecchio gioco:
la modalità di risposta si libera, ma tempo e tentativi restano persistiti.
Una partita personale scaduta non si riapre. Il limite per giocatore è distinto
dalla chiusura dell'evento, configurata dall'admin nella scheda.

`/programmati` è riservato agli admin e mostra la gestione solo in privato;
nel gruppo offre un link che ricontrolla i permessi all'apertura.

Se il giudice non risponde, il tentativo **non viene contato**: il messaggio te lo dice e il
tuo budget resta intero. Dopo qualche risposta non giudicata di fila il bot si ferma da solo e
ti invita a riprovare più tardi, invece di lasciarti bruciare tentativi a vuoto.

### Il gioco segreto di Alduino

Nel gruppo puoi rispondere alla card, a un verdetto di Alduino (SÌ/NO/NON LO SO)
o al riepilogo di `/aldusgame`, senza tornare al messaggio iniziale. Gioco e gestione
hanno comandi distinti, così anche gli admin possono giocare senza aprire il pannello:

- `/aldusgame` mostra stato e quota personale a tutti, admin inclusi;
- `/gestisci_aldusgame` è solo admin e apre la gestione privata già presente in
  `/eventi` (crea, avvia, programma, chiudi). «Vedi partita» apre la vista pubblica;
- `/aldusgame È multiplayer?` fa una domanda;
- `/aldusgame RISPOSTA: Portal 2` tenta il titolo.

Gli argomenti funzionano nel gruppo per entrambi i ruoli, con le stesse quote dei reply.
In privato si può consultare lo stato, ma non giocare o pubblicare una card nel gruppo.
Consultare lo stato non chiama l'AI e non consuma domande o tentativi; nessuna partita
attiva viene segnalata esplicitamente. Il link `manage_twentyq` ricontrolla i permessi
admin, e i bottoni di gestione restano riservati agli admin.

Il comando per giocare è identico per tutti: l'alias breve è stato rimosso. Nei reply,
per tentare il titolo usa `RISPOSTA: nome del gioco`. La card, le istruzioni senza
partita attiva e il riepilogo terminano con «Digita /aldusgame per avere le
informazioni aggiornate». Le scadenze mostrate sono nell'orario della community
(`Europe/Rome`, con ora legale/solare), senza modificare i timestamp UTC nel DB.
Ogni persona ha 5 domande valide e 2 tentativi validi:
duplicati, errori tecnici e proposte di titolo senza `RISPOSTA:` non consumano nulla.
Se il dossier non basta, Alduino risponde **NON LO SO**, senza consumare la domanda,
ridurre il premio o registrare una partecipazione. Non è una garanzia contro ogni
errore dell'AI: il prompt chiede di astenersi quando non può concludere con affidabilità.

La card del gruppo mostra la pagina più recente dello storico. Quando ci sono
più pagine, **📖 Sfoglia lo storico** apre il lettore in privato, con domande
e verdetti numerati: puoi scorrere dall'inizio senza spostare la pagina agli altri
o interrompere un altro gioco. Resta consultabile anche a partita conclusa.
I testi lunghi sono abbreviati.
Titoli come `GTA 5`, `GTA5` e `Grand Theft Auto V` sono equivalenti: grafie sicure e alias
vengono riconosciuti localmente; sigle meno ovvie, traduzioni e refusi plausibili passano
al giudice AI. La sola saga o un altro capitolo non bastano. Se il giudice è indisponibile,
il tentativo non viene consumato. Il maggiore reasoning resta entro i cap esistenti.

Chi registra almeno un turno valido riceve 10 XP alla chiusura, anche se il gioco scade o viene
chiuso da un admin. Se il gruppo indovina, tutti i partecipanti ricevono la stessa quota CoInn.
I CoInn vengono accreditati solo in caso di vittoria. CoInn: 0 su scadenza o chiusura admin.
Con il default di 100 CoInn massimi a persona:

`pool = max(30 × partecipanti, 100 × partecipanti - 6 × domande - 20 × errori)`

Il resto della divisione non viene assegnato a nessuno. Può essere attiva una sola
partita per gruppo, anche con avvii programmati. Le risposte a messaggi di una partita
conclusa non vengono inoltrate a quella nuova. Dopo l'aggiornamento, i vecchi verdetti
non sono riconosciuti retroattivamente: usa `/aldusgame` per un
riepilogo a cui rispondere. La card live e le istruzioni mostrano soltanto un avviso sulla possibile
riduzione del premio, senza percentuali o dettagli tecnici del pool; il calcolo resta invariato.
La chiusura amministrativa resta in `/eventi`; la durata raccomandata è 12 ore. Per il dettaglio di
prodotto e architettura, vedi la [specifica v2](docs/superpowers/specs/2026-08-23-gioco-segreto-alduino-design.md).

### Scommesse (stile Twitch)

Payout **proporzionale** al pool (stile Twitch) e una sola scommessa per utente per evento.
Alla creazione si sceglie la **finestra temporale** entro cui si può puntare (preset
**15m/30m/1h/3h**, durata personalizzata, oppure **♾️ illimitata**). All'avvio parte il
conto alla rovescia: allo scadere la scommessa **si chiude da sola** (non accetta più puntate)
e resta in attesa che un admin **dichiari il vincitore** dal pannello `/gestisci_scommesse`.
Con «illimitata» la chiusura resta manuale, come prima. Nella lista `/scommesse` una scommessa
su cui hai già puntato è marcata **✅**, così lo vedi subito.

---

## XP, Trofei, Ranghi e Tag

Le **monete** (CoInn) sono spendibili e farmabili; gli **XP** sono una metrica di
**merito separata** e **non farmabile**:

- **Si guadagnano XP partecipando, non solo vincendo.** Gli XP arrivano da due fonti:
  - **Eventi curati dagli admin** (XP *senza tetto*, perché non spammabili):
    - **Quiz** — chi gioca prende `QUIZ_XP_PARTICIPATION` di base (basta **1 risposta**),
      `+QUIZ_XP_PER_CORRECT` per ogni risposta giusta, e il podio (1°/2°/3°) un **bonus**
      extra (`QUIZ_XP_PODIUM_FIRST/SECOND/THIRD`).
    - **Scommesse** — piazzare una scommessa dà `XP_PER_BET_PLACED` di partecipazione;
      se vinci, `XP_PER_BET_WON` in più.
    - **Assegnazione manuale** admin (`/dai_xp`, `/set_xp`, Airdrop XP).
  - **Quota giornaliera con tetto** (anti-farm): il `/daily` dà `XP_PER_DAILY_CLAIM`,
    limitato a `XP_DAILY_PARTICIPATION_CAP` XP al giorno per utente (lato server).
- **Trofei** (stile PlayStation): achievement con **rarità** Bronzo/Argento/Oro/Platino,
  sbloccati da condizioni — saldo, streak, scommesse, **XP**, **acquisti alla Locanda**
  (per oggetto / per categoria), **podio nel Trivia**, e **collezioni** (sblocca tutti i
  trofei di un set). Li vedi con `/traguardi` (raggruppati per rarità) e `/catalogo_badge`.
- **Livelli & Ranghi** (stile GTA Online): gli XP si traducono in un **livello numerico** —
  ogni livello costa il **15% in più** del precedente (configurabile) — ed è il livello, non
  l'XP grezzo, a essere mostrato su profilo, traguardi e classifiche. I **nomi rango** (Novizio
  → Veterano → Leggenda) sono titoli mappati su **fasce di livello** (personalizzabili via CSV);
  level-up e rank-up vengono annunciati. Gli admin vedono il sistema completo con `/lista_ranghi`.
- **La Locanda** (`/locanda`): 🏷️ **tag cosmetici** (flair, acquisto una tantum) e 🍖 **menù
  di consumabili** (cibi/bevande riacquistabili che riempiono la 🎒 **dispensa** mostrata sul
  profilo). Dalla dispensa consumi **una singola unità**, senza perdere acquisti storici o
  trofei. Con **`/offri`**, in risposta a un membro nel gruppo, scegli e confermi in privato:
  puoi comprare dal menù oppure regalare una tua scorta senza nuove spese. Il destinatario
  può consumare il regalo dal messaggio nel gruppo o conservarlo. Inviti personali di
  10 minuti, massimo 5 aperti e un'offerta confermata al minuto. «Le mie offerte» recupera
  le ultime 10 ricevute, anche dopo restart; se l'annuncio fallisce, il regalo resta nella
  dispensa e si può ritentare la sola pubblicazione senza comprare di nuovo.
  L'annuncio mette in evidenza il nome cliccabile del destinatario. Il consumo mostra
  un popup e aggiorna la card già pubblicata; Alduino aggiunge una battuta breve con
  il profilo AI light e budget esistente (massimo una chiamata al minuto per persona,
  fallback locale). Le consumazioni personali restano private, senza postare nel gruppo.
  **Nessun vantaggio nei giochi**, bonus economico o permesso Telegram.

### Personalizzare con i CSV

Nomi, soglie, rarità e prezzi sono **modificabili senza ricompilare**, via CSV nella
cartella dati montata (`CATALOG_DIR`, default `data/`):

```bash
cp catalogs/trophies.example.csv               data/trophies.csv
cp catalogs/ranks.example.csv                  data/ranks.csv
cp catalogs/shop_cosmetics.example.csv         data/shop_cosmetics.csv
cp catalogs/consumable_categories.example.csv  data/consumable_categories.csv
cp catalogs/consumables.example.csv            data/consumables.csv
# edita data/*.csv e RIAVVIA il bot (i cataloghi si leggono all'avvio)
```

Se un file manca o è malformato, il bot usa i **default integrati** (le righe non valide
vengono saltate e segnalate nei log). Vedi [catalogs/README.md](catalogs/README.md) per il formato.

---

## Struttura del Progetto

```text
gaming-community-bot/
├── src/                              # 📦 sorgente applicativo (src-layout)
│   ├── main.py                       # bootstrap: middleware, router, polling, scheduler
│   ├── config_data/config.py         # Settings (pydantic-settings)
│   ├── database/{connection,models}.py
│   ├── services/                     # logica DB-side (no commit): economy, xp, badge, bet,
│   │                                 #   shop, quiz, admin, moderation, schedule, ai,
│   │                                 #   catalog_loader, giochi AI, cache/sync IGDB
│   ├── handlers/                     # common, onboarding, economy, betting, badges,
│   │                                 #   leaderboard, shop, quiz, schedule, fun_ai, admin,
│   │                                 #   admin_betting, admin_dashboard, backup, events,
│   │                                 #   event_types/ (registro tipi-evento)
│   │   └── errors.py                 # handler globale dp.errors (log con contesto + risposta utente)
│   ├── keyboards/                    # InlineKeyboard builders (incl. admin_dashboard_kb)
│   ├── filters/admin_filter.py       # IsAdminFilter / IsAdminCallbackFilter / is_admin
│   ├── exceptions/economy.py
│   └── middlewares/{db_middleware,group_guard,rate_limit}.py
├── catalogs/                         # template CSV (trofei/ranghi/cosmetici) + README
├── tests/{conftest.py, unit/, integration/}
├── .github/workflows/{tests,docker-image,compose-artifact}.yml
├── Dockerfile · .dockerignore · docker-compose.yml
├── pyproject.toml                    # pytest (pythonpath=src) + coverage (source=src)
├── requirements.txt · requirements-dev.txt
├── .env.example · STEERING.md · README.md
└── data/                             # volume runtime (sqlite); .gitkeep tracciato
```

---

## Configurazione (estratto)

| Variabile | Default | Note |
| --- | --- | --- |
| `BOT_TOKEN` | — | obbligatorio |
| `DB_URL` | `sqlite+aiosqlite:///./data/bot.db` | in produzione: PostgreSQL |
| `GROUP_ID` | `0` | supergruppo in forma `-100…`; `0` = guard disattivato |
| `ADMIN_IDS` | `[]` | lista separata da virgole |
| `EXTERNAL_MODERATION` | `false` | delega delle azioni disciplinari dell’intera istanza |
| `FSM_STORAGE` | `memory` | `redis` in produzione (`REDIS_URL`) |
| `OPENROUTER_API_KEY` | — | unica chiave runtime AI; vuota = AI non disponibile |
| `AI_MONTHLY_BUDGET_USD` | `5.00` | hard cap interno persistente per mese UTC (`0` lo disabilita esplicitamente) |
| `OPENROUTER_CHAT_MODELS` | `z-ai/glm-5.3-flash` | fallback ZDR della chat |
| `OPENROUTER_FUN_MODELS` | `z-ai/glm-5.3-flash` | fallback one-shot, senza memoria |
| `OPENROUTER_REASONING_TOKEN_ALLOWANCE` | `1024` | thinking GLM aggiuntivo, incluso nel tetto totale e nella prenotazione |
| `OPENROUTER_LIGHT_MODELS` | `inclusionai/ling-3.0-flash` | corsia di maestro/drama/insulta, senza thinking |
| `OPENROUTER_CHAT_REASONING_EFFORT` | `high` | solo chat, `low`/`high` compatibili con GLM |
| `OPENROUTER_CHAT_REASONING_TOKEN_ALLOWANCE` | `2048` | margine chat prenotato prima della rete |
| `AI_COOLDOWN_SECONDS` | `10` | cooldown AI condiviso per utente, admin esenti |
| `GEMINI_API_KEY` | — | primo provider gratuito per giochi AI e chat di Alduino |
| `TWENTYQ_V2_ENABLED` | `false` | mantiene disabilitate le nuove partite premianti finché il rollout non è approvato |
| `TWENTYQ_PROVIDER_DEADLINE_SECONDS` | `25` | deadline del gioco; unico adapter runtime OpenRouter |
| `TWENTYQ_GEMINI_MODEL` / `_GROQ_MODEL` / `_OPENROUTER_MODEL` | `gemini-3.8-flash` / `openai/gpt-oss-20b` / `z-ai/glm-5.3-flash` | modelli strutturati del gioco segreto v2 |
| `TWENTYQ_OPENROUTER_BUDGET_USD` / `OPENROUTER_OTHER_BUDGET_USD` | `4.00` / `1.00` | lane cap mensili dentro `AI_MONTHLY_BUDGET_USD=5.00` |
| `TWENTYQ_MAX_COINS_PER_PARTICIPANT` | `1000` | cap hard del massimo CoInn scelto dall'admin |
| `ALDUINO_PROVIDER_DEADLINE_SECONDS` | `30` | deadline totale chat; timeout richiesta `OPENROUTER_TIMEOUT_SECONDS` |
| `ALDUINO_GEMINI_MODEL` | `gemini-3.8-flash` | modello conversazionale, separato dai giochi strutturati |
| `OPENROUTER_JUDGE_MODEL` | `openai/gpt-oss-120b` | stesso giudice strict, budget lane `openrouter_other` |
| `ALDUINO_HISTORY_TURNS` / `_CHARS` | `10` / `8000` | limiti della memoria per ramo |
| `ALDUINO_MEMORY_ROWS_PER_GROUP` | `1000` | cap persistente per gruppo, con potatura automatica |
| `ALDUINO_CAPTURE_GROUP_CONTEXT` | `true` | abilita cattura e lettura della memoria ambientale |
| `ALDUINO_GROUP_CONTEXT_MESSAGES` / `_CHARS` | `80` / `24000` | finestra ambientale inviata al modello |
| `ALDUINO_GROUP_MEMORY_ROWS` | `3000` | rolling transcript locale; richiede privacy mode Telegram disabilitata |
| `IGDB_CLIENT_ID` / `IGDB_CLIENT_SECRET` | — | abilita il catalogo IGDB in cache; app Twitch confidential |
| `IGDB_CATALOG_SIZE` | `300` | giochi principali più noti mantenuti nella cache del gioco segreto v2 (20 Domande è legacy v1) |
| `IGDB_MIN_RATING_COUNT` | `100` | soglia minima di valutazioni IGDB per escludere titoli oscuri |
| `IGDB_SYNC_INTERVAL_HOURS` | `24` | frequenza massima di aggiornamento del catalogo IGDB |
| `CATALOG_DIR` | `data` | cartella con i CSV opzionali (trofei/ranghi/cosmetici) |
| `XP_DAILY_PARTICIPATION_CAP` | `50` | tetto XP *capped* per utente al giorno |
| `XP_PER_DAILY_CLAIM` | `10` | XP (capped) sul `/daily` |
| `XP_PER_BET_PLACED` | `10` | XP (evento) per aver piazzato una scommessa |
| `XP_PER_BET_WON` | `25` | XP (evento) extra se la scommessa vince |
| `QUIZ_XP_PARTICIPATION` | `20` | XP (evento) per aver giocato il quiz (≥1 risposta) |
| `QUIZ_XP_PER_CORRECT` | `10` | XP (evento) per ogni risposta corretta |
| `QUIZ_XP_PODIUM_FIRST` / `_SECOND` / `_THIRD` | `50` / `30` / `20` | bonus podio quiz |
| `XP_LEVEL_BASE` | `100` | XP per salire dal livello 1 al 2 |
| `XP_LEVEL_GROWTH` | `1.15` | ogni livello costa +15% del precedente |
| `BOT_IMAGE` | `gaming-community-bot:local` | immagine usata dal compose (override → GHCR) |

PostgreSQL e Redis sono già pronti nel `docker-compose.yml`.

---

## Inline mode (eventi)

Il bot risponde a `@<bot>` con gli eventi utilizzabili adesso e quelli in
programma, con data e ora locale. Le query `aperti`/`live` e
`prossimi`/`coming soon` filtrano le due viste. Le card sono read-only: l'azione
apre un vero deep-link quando l'evento si gioca in privato; i sondaggi e i giochi
collaborativi non mostrano pulsanti finti.

Attivazione (una volta, con @BotFather):
1. `/setinline` → testo: `Eventi aperti e in arrivo`
2. `/setinlinefeedback` → non serve (nessuna mutazione su `chosen_inline_result`).

Sicurezza: il gate membership (`GroupGuard`) si applica anche alle inline query;
chi non è membro del gruppo non può usare la superficie inline.

---

## Aggiungere un Nuovo Handler

1. Crea `src/handlers/nuovo.py`:

```python
from aiogram import Router
from aiogram.filters.command import Command
from aiogram.types import Message

router = Router()

@router.message(Command("nuovo"))
async def cmd_nuovo(message: Message) -> None:
    await message.answer("Ciao dal nuovo handler!")
```

1. Registralo in `src/handlers/__init__.py`, **prima di `common.router`** (che è il
   catch-all e deve restare ultimo):

```python
from handlers import ..., nuovo

ROUTERS: tuple[Router, ...] = (
    ...
    nuovo.router,
    common.router,      # ← resta ultimo
)
```

Se te ne dimentichi, `tests/unit/test_router_order.py` fallisce: cammina il package e
pretende che ogni modulo con un `router` sia registrato. Senza quel test un handler
non registrato è semplicemente morto, senza nessun errore.

Vedi **STEERING.md** per regole vincolanti (DI negli handler, no-commit nei service,
ordine middleware/router, filtri admin, ecc.).

---

## FAQ

**Il bot non risponde a `/start`** → controlla `BOT_TOKEN` e che non giri già un altro processo.

**`ValidationError: bot_token field required`** → manca `.env` nella root del progetto.

**Errore `aiosqlite` al primo avvio** → crea la cartella dati: `mkdir -p data`.

**Resettare il database (sqlite)** → ferma il bot, cancella `data/bot.db`, riavvia.

**Un admin non viene riconosciuto** → verifica che `GROUP_ID` sia l'ID del supergruppo in
forma **negativa `-100…`** e che il bot sia nel gruppo.

**Log in Docker** → `docker compose logs -f bot`.

---

## Licenza

MIT — Usalo, modificalo, distribuiscilo liberamente.
