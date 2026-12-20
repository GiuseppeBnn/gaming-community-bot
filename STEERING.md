# STEERING — Gaming Community Bot

> Documento normativo per lo sviluppo. Leggi questo prima di modificare qualsiasi file.

---

## 0. Layout del progetto (src-layout)

Il **codice applicativo vive sotto `src/`**; i `tests/` restano nella root.

- I package restano **top-level a livello di import** (`from config_data.config import settings`,
  `from handlers.admin import …`) perché `src/` è sul path: `pyproject.toml` ha
  `pythonpath = ["src"]` per i test, l'app si avvia con `python src/main.py`, l'immagine usa
  `COPY src/ ./src/`.
- **Convenzione di questo documento:** i path di modulo citati (es. `handlers/quiz.py`,
  `services/quiz_service.py`) sono **relativi a `src/`**. I path di test/infra
  (`tests/…`, `.github/…`, `docker-compose.yml`) sono relativi alla root.
- Coverage: `--cov=src` (vedi `pyproject.toml`).

---

## 1. Stack e versioni vincolanti

| Dipendenza | Versione | Note |
|---|---|---|
| Python | **3.12** | Una versione sola, ovunque: Dockerfile, CI, `ruff target-version`, `mypy python_version`, venv locale. Prima la CI girava 3.11 e il venv 3.12, quindi «verde in locale» non era la stessa affermazione di «verde in produzione». Se la cambi, cambiala in tutti e cinque i posti — **e gira `pytest -W error::DeprecationWarning`**, che è ciò che ha fatto emergere le `datetime.utcnow()` (deprecate dalla 3.12, in rimozione) quando siamo saliti. Oggi la suite passa anche con quel flag; non è un gate in CI apposta, perché una dipendenza che inizia a deprecare bloccherebbe la build per una cosa non nostra |
| `from __future__ import annotations` | in ogni modulo | Annotazioni pigre: i modelli SQLAlchemy e le firme dei service si auto-referenziano senza virgolette, e i tipi non vengono valutati all'import |
| aiogram | **3.30.0** | **Non** usare aiogram 2.x — API completamente diversa. Il floor è `3.14.0` e non è arbitrario: è ciò che `aiogram_dialog >= 2.3.0` richiede (`Requires-Dist: aiogram>=3.14.0`). Chi volesse tornare sotto quella soglia deve prima togliere aiogram-dialog |
| SQLAlchemy | 2.0 (async) | `mapped_column`, `Mapped[T]`, `AsyncSession` |
| pydantic-settings | 2.x | `BaseSettings`, `SettingsConfigDict` |
| DB prod | PostgreSQL 16 (asyncpg) | |
| DB dev | SQLite (aiosqlite) | default in `.env` locale |
| FSM storage | `MemoryStorage` (dev) / `RedisStorage` (prod) | configurabile via `.env` |
| aiohttp | 3.10.11 | client async per tutte le chiamate LLM — **mai** librerie HTTP bloccanti |
| LLM | OpenRouter | Ling 3.0 Flash per fun leggeri; GLM 5.3 Flash chat/fun/gioco, GPT-OSS 120B giudice strict; tutto nel budget |
| ruff | 0.16.0 (dev) | **gate CI** su `src/`, ruleset `E9,F,B,ASYNC` — vedi sotto |
| mypy | 2.3.0 (dev) | **gate CI**, non-strict, plugin `pydantic.mypy` — vedi sotto |

### Gate statici (CI, config in `pyproject.toml`)

Entrambi girano **dopo** pytest in `tests.yml` (un nit di lint non deve nascondere un test rosso)
ed erano **a zero findings** quando sono stati introdotti: ogni fallimento è una regressione nuova,
non rumore preesistente da imparare a ignorare.

- **ruff**, ruleset ristretto di proposito: `E9` (sintassi), `F` (pyflakes: nomi non definiti,
  import morti, f-string rotte), `B` (bugbear), `ASYNC` (**I/O bloccante dentro `async def`** — su
  un bot async è uno stallo dell'intero event loop, non un dettaglio di stile). Allargare a
  `I`/`UP`/`SIM`/`RUF100` sono ~130 autofix quasi tutti cosmetici: vale un commit dedicato, non
  un gate rosso. Il gate copre **`src/`**; `tests/` ha ancora ~21 findings preesistenti.
- **mypy**, non-strict, su `services`/`database`/`utils`/`config_data`/`filters`. `handlers/` è
  escluso per ora (è il layer meno annotato): aggiungerlo per-modulo quando viene migrato.
  `disallow_untyped_defs` resta **off**.

---

## 2. Config

File: `config_data/config.py`

**Pattern obbligatorio:** singleton `settings = Settings()` — **mai** `get_settings()`.

```python
from config_data.config import settings
settings.bot_token  # usage
```

Campi importanti:
- `bot_token: str` — obbligatorio
- `db_url: str` — default SQLite dev (`sqlite+aiosqlite:///./data/bot.db`)
- `group_id: int` — **0 significa "non configurato"** → GroupMemberMiddleware bypassa tutto
- `admin_ids: list[int]` — parse da stringa CSV via `@field_validator`
- `daily_reward_coins: int` — **NON `daily_reward`** — matcha la `.env`
- `daily_min_hours: int` (default 6) — gap minimo dall'ultima riscossione, **in AND** con il reset di mezzanotte del `/daily` (§10.a). Tenere **< 24**
- `fsm_storage: str` — `"memory"` | `"redis"`. Il default del **campo** resta `"memory"` (dev e test); a spedire `redis` è **`.env.example`**, ed è un cambio del 2026-08-02: prima non lo faceva perché `_build_storage` intercettava solo l'`ImportError` del pacchetto e non una connessione fallita, quindi con Redis irraggiungibile il bot non degradava, **non partiva** — e perdere un flusso di creazione vale meno che perdere il bot. Ora quel baratto non esiste: `_build_storage` fa un `ping` all'avvio e, se Redis non risponde, logga un warning e riparte con `MemoryStorage`. Il costo residuo è dichiarato nel log: con la memoria, ogni conversazione FSM aperta muore al riavvio del container (Watchtower ricrea l'immagine ogni `WATCHTOWER_POLL_INTERVAL: 600`). Il degrado non è silenzioso: passa dagli alert admin (§26). **Trappola per chi un giorno adottasse una libreria che usa `StorageKey.destiny`** (`aiogram_dialog` lo fa: scrive stack e contesto sotto `"aiogd:stack:"` / `"aiogd:context:…"`): `DefaultKeyBuilder` **solleva `ValueError`** per qualunque destiny diverso da `"default"`, quindi servirebbe `key_builder=DefaultKeyBuilder(with_destiny=True)` in `_build_storage`, e con Redis raggiungibile il bot morirebbe al primo messaggio senza. Oggi **non** si passa, di proposito: nessun codice qui scrive un destiny non-default, e il flag aggiungerebbe un suffisso `:default` anche alle chiavi normali, orfanando le chiavi FSM già scritte. Costo zero adesso, da pagare una volta sola se e quando servirà
- `redis_url: str`
- `groq_api_key: str` — solo harness eval espliciti, non attiva traffico runtime
- `groq_model: str` — default `"qwen/qwen3.8-27b"`; il default ritirato `qwen/qwen3.6-27b` (14 settembre 2026) viene normalizzato al successore anche da un `.env` esistente (`llama-3.3-70b-versatile` è **spento** dal 16 agosto 2026, come il `llama3-70b-8192` prima di lui)
- `groq_reasoning_effort: str` — default `"none"`, mandato **solo se non vuoto**. `qwen3.8` supporta reasoning opzionale: `none` lo disabilita esplicitamente, mentre il parser elimina eventuali `<think>…</think>` residui. È specifico del modello (`openai/gpt-oss-*` rifiuta `"none"`), quindi si cambia insieme a `GROQ_MODEL`; svuotarlo omette il campo
- **OpenRouter**: `openrouter_api_key`; CSV `openrouter_chat_models` / `openrouter_fun_models` (default GLM 5.3 Flash); tetti di prezzo e cap persistente 5 USD invariati. I selettori legacy vengono ritirati e ignorati in modo compatibile; non esistono route runtime gratuite. Thinking chat `high`/2048 indipendente dal profilo standard `low`/1024, sempre prenotato insieme alla risposta
- **Gioco segreto v2**: `twentyq_v2_enabled` resta **false** fino al rollout; Solo OpenRouter usa timeout 12 s, deadline 25 s e storia bounded 24 turni / 12.000 caratteri. I lane cap 4 USD (`twentyq`) + 1 USD (altre richieste) vivono dentro il cap globale di 5 USD. Le regole 20 Domande sono **legacy v1**.
- **Contesto Alduino**: `alduino_capture_group_context` abilita sia scrittura sia lettura del transcript ambientale; `alduino_group_context_messages` / `_chars` limitano ciò che esce, `alduino_group_memory_rows` limita il rolling transcript locale. La cattura completa richiede privacy mode Telegram disabilitata
- `ai_cooldown_seconds: int` (default 10) — cooldown condiviso comandi AI/chat per non-admin
- `external_moderation: bool = False` — delega delle azioni disciplinari per tutta l’istanza (§18).
- `moderation_pilot: off|inbox|assisted`, default off; `moderator_ids` CSV ordinato,
  `moderation_contact_url` Telegram verificato e `moderation_ai_model` vuoti di default.
  I comandi storici usano `settings.legacy_moderation`; le azioni dei casi usano
  `settings.case_actions` e richiedono la configurazione completa.
- `warn_mute_threshold: int` (default 3), `warn_ban_threshold: int` (default 5), `warn_mute_duration_seconds: int` (default 3600) — sistema warn admin
- **XP quiz** (evento, uncapped): `quiz_xp_participation` (20, per ≥1 risposta), `quiz_xp_per_correct` (10, per risposta giusta), `quiz_xp_podium_first/second/third` (50/30/20, bonus podio)
- **Premi quiz per-rango**: `quiz_default_first` (1000), `quiz_default_second` (500), `quiz_default_third` (250), `quiz_default_consolation` (100) — default suggeriti nella creazione; `quiz_participation_floor_ratio` (0.2) + `quiz_participation_floor_min` (25) → minimo garantito = `max(floor_min, round(consolation*ratio))` (limitato alla consolazione), condiviso da quiz e guess/sound
- **XP & cataloghi** (§12.1/§12.2): `catalog_dir: str` (default `"data"`, dir dei CSV trofei/ranghi/cosmetici); `xp_daily_participation_cap: int` (default 50, tetto XP *capped*/giorno); `xp_per_daily_claim: int` (default 10); **XP scommesse** (evento, uncapped) `xp_per_bet_placed` (10, per puntata) + `xp_per_bet_won` (25, extra se vince); **curva livelli** `xp_level_base: int` (default 100, XP per il Lv 1→2) + `xp_level_growth: float` (default 1.15, +15%/livello)
- **Premi sondaggio** (evento, uncapped, §18.2): `poll_reward_coins: int` (default 25), `poll_reward_xp: int` (default 10) — default suggeriti in creazione, pagati a **ogni votante** alla chiusura; 0 in un campo ne spegne quella metà
- `scheduler_timezone: str` (default `"Europe/Rome"`), `scheduler_poll_interval: int` (default 20) — scheduler eventi
- **Backup & export** (§25): `backup_dir: str` (default `"backups"`), `backup_state_interval_hours: int` (24), `backup_state_keep: int` (5), `backup_chat_interval_hours: int` (168), `backup_max_message_chars: int` (4096); **MTProto** `telegram_api_id: int` (0), `telegram_api_hash: str` (""), `telegram_session: str` ("") — creds vuote ⇒ archivio chat disattivato (la `telegram_session` è una **credenziale sensibile**, solo `.env`)

---

## 3. Schema DB

File: `database/models.py`

### Tabelle principali

```
users           (tg_id PK BigInt, username, full_name, xp, onboarding_completed,
                 last_daily_claim, daily_streak, bets_won, transfers_made,
                 cosmetic_tag, rank_slug, xp_today, xp_today_date, created_at)
wallets         (id PK, tg_id FK unique → users, coins)
ledger          (id PK, from_tg_id, to_tg_id, amount, tx_type, description,
                 reference_id FK → betting_events, created_at)
badges          (id PK, slug unique, name, description, icon_emoji, category,
                 rarity, xp_reward, condition_type, condition_value, condition_param)
                 ← rarity = trofei (§12); condition_param = scope condizioni parametriche
user_badges     (id PK, user_tg_id FK, badge_id FK, earned_at, notified)
                UniqueConstraint(user_tg_id, badge_id)
betting_events  (id PK, title, description, creator_tg_id FK, status, resolution_option_id,
                 betting_window_seconds, closes_at, created_at, locked_at, resolved_at)
                 ← betting_window_seconds = finestra scelta alla creazione (NULL/0 = illimitata);
                   closes_at = scadenza armata all'apertura (= utcnow()+window), auto-lock via scheduler
betting_options (id PK, event_id FK, label, odds_multiplier, total_wagered)
user_bets       (id PK, user_tg_id FK, event_id FK, option_id FK, amount,
                 potential_win, status, placed_at, settled_at)
                UniqueConstraint(user_tg_id, event_id)  ← un solo bet per utente per evento
shop_purchases  (id PK, user_tg_id BigInt, item_key, group_id, target_tg_id,
                 cost, purchased_at, success, error_reason)
warnings        (id PK, user_tg_id BigInt index, group_id, issued_by_tg_id,
                 reason, active Bool, created_at)   ← sistema warn/strike admin
admin_actions   (id PK, admin_tg_id BigInt index, action_type, target_tg_id index,
                 group_id, amount, detail, created_at)   ← audit log azioni admin
quizzes         (id PK, title, description, creator_tg_id, status, group_id,
                 prize_coins [legacy pool], prize_first, prize_second, prize_third,
                 prize_consolation, prize_min, created_at, started_at, finished_at)
quiz_questions  (id PK, quiz_id FK, position, text, options_json, correct_option_id,
                 explanation, open_period, tg_poll_id index, sent_at)
quiz_answers    (id PK, quiz_id index, question_id FK, user_tg_id, selected_option_id,
                 is_correct, response_ms, answered_at)  UniqueConstraint(question_id, user_tg_id)
quiz_polls      (id PK, quiz_id FK index, question_id FK, user_tg_id, token unique,
                 state, option_order_json, chat_id, message_id, tg_poll_id unique,
                 shown_at, expires_at, lease_until) UniqueConstraint(question_id, user_tg_id)
                 ← un poll nativo privato per domanda/giocatore, nuova tabella create_all
scheduled_tasks (id PK, task_type [quiz|poll|bet], ref_id, payload_json, run_at index,
                 status, created_by_tg_id, group_id, created_at, executed_at, error)
game_podiums    (id PK, user_tg_id BigInt index, game_key index, rank, ref_id, created_at)
                 ← podio per gioco (trivia|guess|sound); fuel trofei podium_count/first_place_count (§12)
poll_templates  (id PK, question, options_json, creator_tg_id, status, group_id,
                 description, prize_coins, prize_xp, closes_at, tg_poll_id index,
                 message_id, chat_id, created_at, used_at)
                 ← sondaggio pre-creato: ready→running→finished. premio opzionale (CoInn+XP a
                   ogni votante), descrizione, chiusura automatica su closes_at; tg_poll_id/
                   message_id/chat_id armati all'avvio per stopPoll + payout (§18.2)
poll_votes      (id PK, poll_id FK, user_tg_id, option_ids_json, voted_at)
                 UniqueConstraint(poll_id, user_tg_id) ← voti tracciati dagli update poll_answer
                   (sondaggio NON anonimo): l'unico modo di sapere CHI premiare (§18.2)
```

### Enums (str, Enum — valori in DB come stringa)

```python
TransactionType: deposit | withdrawal | transfer_out | transfer_in |
                 bet_placed | bet_won | bet_refund | admin_credit |
                 admin_debit | daily_reward | shop_purchase | quiz_reward |
                 poll_reward

EventStatus:     open | locked | resolved | cancelled
BetStatus:       pending | won | lost | refunded
```

### Regole di schema da non violare

- `Wallet` è **separato** da `User` — `User.coins` non esiste
- La valuta si chiama **CoInn** (invariante, scritta esattamente così) nei testi utente; la colonna/attributo DB resta `Wallet.coins` (NON rinominare il campo, solo le stringhe visibili)
- `LedgerEntry` traccia ogni movimento — `amount` positivo per credit, negativo per debit
- `Wallet.coins` e `LedgerEntry.amount` sono **`BigInteger`** (int64): saldi/airdrop accumulati possono superare int32. Modifiche di **tipo** colonna su tabelle esistenti ⇒ voce `ALTER TABLE … ALTER COLUMN … TYPE …` in `_MIGRATIONS` (idempotente: ri-applicare lo stesso tipo è no-op; solo Postgres, SQLite tipizza dinamicamente)
- `bot_state` (key/value) è una tabella **nuova** (no `_MIGRATIONS`): persiste l'id gruppo effettivo dopo una migrazione Telegram (§13, `group_registry`)
- `UserBet` ha UniqueConstraint(user_tg_id, event_id) — un utente non può scommettere due volte sullo stesso evento
- `daily_streak`, `bets_won`, `transfers_made` su `User` vengono aggiornati nei rispettivi service — **non** calcolati on-the-fly
- `User.is_banned` (bool, default false) è il **ban bot-level** (§18, `BannedUserMiddleware`): aggiunto a `users` *dopo* il primo deploy → ha la sua voce `ALTER TABLE … ADD COLUMN IF NOT EXISTS is_banned …` in `_MIGRATIONS`. Si muta **solo** via `admin_service.set_user_banned`; **non** è una condizione-milestone (regola 10 non coinvolta)
- `User.xp` è una **metrica di merito separata dalle monete** e si muta **solo** via `xp_service` (§12.1). Lato display si mostra il **livello** (curva geometrica, §12.1), non l'XP grezzo. `xp_today`/`xp_today_date` sono il contatore del **tetto giornaliero** delle sorgenti capped; `rank_slug` è l'ultimo **tier** (nome rango) visto, per annunciare i tier-up; `cosmetic_tag` è il flair acquistato nel negozio (§11)
- `warnings`/`admin_actions`/`quizzes`/`quiz_questions`/`quiz_answers`/`scheduled_tasks`/`game_podiums` sono tabelle **nuove**: create da `create_all`. Le **colonne premio per-rango** (`prize_first/second/third/consolation/min`), le colonne progressione di `users` (`cosmetic_tag`, `rank_slug`, `xp_today`, `xp_today_date`), `badges.rarity` e **`badges.condition_param`** sono invece state aggiunte a tabelle esistenti *dopo* il primo deploy → hanno voci `ALTER TABLE … ADD COLUMN IF NOT EXISTS …` in `_MIGRATIONS` (idempotenti, solo Postgres; SQLite ricrea da `create_all`). Regola: colonne aggiunte a tabelle esistenti ⇒ voce in `_MIGRATIONS`; tabelle nuove ⇒ no.
- `alduino_group_messages` è il transcript locale bounded; `ai_budget_periods` contiene cap/speso/prenotato del mese e `ai_usage_log` il ledger prompt-free per richiesta. Sono tabelle nuove create da `create_all`, quindi non richiedono `_MIGRATIONS`
- `ai_game_sessions`/`ai_game_turns`/`twenty_questions_games` sono aggregate, ledger valido e strategia del gioco segreto v2; `ai_game_reward_settlements`/`_allocations` registrano policy e pagamenti, `ai_game_provider_attempts` audit prompt-free, `ai_game_catalog_entries`/`_draws` catalogo e rotazione. Sono tabelle nuove `create_all`; 20 Domande è **legacy v1**.
- `poll_votes` è una tabella **nuova** (create_all, niente `_MIGRATIONS`). Le colonne premio/chiusura/handle di `poll_templates` (`description`, `prize_coins`, `prize_xp`, `closes_at`, `tg_poll_id`, `message_id`, `chat_id`) sono aggiunte a una **tabella esistente** *dopo* il primo deploy → hanno voci `ALTER TABLE … ADD COLUMN IF NOT EXISTS …` in `_MIGRATIONS` (regola sopra). La delete di un sondaggio rimuove i suoi `poll_votes` **esplicitamente** (`delete_poll`): l'`ON DELETE CASCADE` del FK non è applicato da SQLite senza pragma e non c'è relationship ORM da cui cascatare
- `quiz_questions.options_json` è una lista di stringhe serializzata in JSON (helper `quiz_service.question_options`); `scheduled_tasks.payload_json` è il config JSON per poll/bet (helper `schedule_service.task_payload`); `poll_templates.options_json`/`poll_votes.option_ids_json` sono liste JSON (`poll_service.options_of`, voti dagli update `poll_answer`)
- timestamp scheduler in **UTC naive** (`schedule_service.utcnow()`); `parse_run_at` converte l'orario locale (`scheduler_timezone`) in UTC naive
- `Warning.active` è un **soft-delete**: `clear_warnings` setta `active=False`, non cancella la riga (storico preservato)
- ordinamento warn: `(created_at DESC, id DESC)` — secondary sort per la precisione-al-secondo di SQLite (stesso motivo di `get_history`)

---

## 4. Dependency injection negli handler

Il `DbSessionMiddleware` inietta la sessione DB con la chiave **`db_session`**.

```python
# CORRETTO
async def cmd_example(message: Message, db_session: AsyncSession) -> None: ...

# SBAGLIATO — non funziona
async def cmd_example(message: Message, session: AsyncSession) -> None: ...
```

---

## 5. Regola dei commit nei service

I service **non committano mai** — il commit è responsabilità del handler.

```python
# Nel service
async def credit(...) -> None:
    await _add_coins(session, tg_id, amount)   # UPDATE ... SET coins = coins + :n
    await session.refresh(wallet, ["coins"])   # l'istanza in sessione dice la verità (§22)
    session.add(LedgerEntry(...))
    # NO commit qui

# Nel handler
await economy_service.credit(db_session, tg_id, amount, ...)
await db_session.commit()  # ← qui
```

**Eccezioni:** `shop_service.record_purchase` / `mark_success` committano l'audit trail separato;
`ai_budget.reserve` / `settle` usano sessioni tecniche proprie perché prenotazione e consuntivo devono
chiudersi rispettivamente **prima** e **dopo** la rete, mai dentro la transazione Telegram. Non ricevono
la sessione del handler e non memorizzano prompt/completion: è l'eccezione esplicita e prompt-free
all'owner normale handler.

---

## 6. Ordine middleware (critico)

```python
dp.update.middleware(RateLimitMiddleware())    # 1. rate-limit (12 req/10s per utente)
dp.update.middleware(DbSessionMiddleware())    # 2. DB session + upsert utente
dp.update.middleware(BannedUserMiddleware())   # 3. bannati dal bot → scarto SILENZIOSO
dp.update.middleware(GroupMemberMiddleware())  # 4. blocca non-membri in privato
dp.update.middleware(GroupContextMiddleware()) # 5. transcript locale best-effort, dopo i guard
```

**Non invertire.** Il DB middleware deve girare prima dei guard perché:
- `BannedUserMiddleware` (§18) legge `User.is_banned` via `db_session` e **scarta in silenzio**
  (nessuna risposta, ovunque) gli update di un utente bannato dal bot — i dati restano intatti;
- `GroupMemberMiddleware` fa una API call che richiede il bot (dal framework), non la sessione DB.
- `GroupContextMiddleware` non deve precedere ban/group guard: apre una propria transazione breve e
  registra solo testo umano autorizzato del gruppo effettivo; comandi, bot e altre chat sono ignorati.

`GroupMemberMiddleware` ispeziona sia gli eventi diretti sia il payload del contenitore
`Update` passato da `dp.update.middleware`; inoltra sempre l'oggetto originale al dispatcher.
I `PollAnswer` non hanno chat, quindi sono trattati come privati per il controllo membership.

---

## 7. Ordine router (critico)

Dichiarato **in un posto solo**: `handlers/__init__.py`, come tupla `ROUTERS` + `register(dp)`.
`main.py` chiama `handlers.register(dp)` e non sa più nulla dell'ordine.

```python
# handlers/__init__.py
ROUTERS: tuple[Router, ...] = (
    group_events.router,    # migrazione/chat_member: ordine indifferente
    reports.router,         # prompt privati prima delle FSM dei giochi
    onboarding.router,
    economy.router,
    admin_betting.router,   # ← DEVE stare prima di betting
    betting.router,
    ...
    common.router,          # ← DEVE stare per ultimo (fallback comandi + callback non gestite)
)
```

`admin_betting` prima di `betting` perché in fondo ad `admin_betting.router` c'è un catch-all deny
per il prefisso `f"{AdminBetCb.__prefix__}:"`. Se `betting.router` fosse registrato prima, i
callback `AdminBetCb` non verrebbero mai visti dall'admin.

> **`tests/unit/test_router_order.py` lo verifica**, e la cosa che vale più delle due
> asserzioni sull'ordine è la terza: **cammina il package** e pretende che ogni modulo che
> definisce un `router` sia in `ROUTERS`. Un `handlers/foo.py` nuovo che nessuno registra è
> semplicemente morto — nessun errore, nessun log, i comandi non partono. Nessuna lista di
> esclusioni: chi non va registrato (`_privacy`, `_trophy_announce`, `errors`) non definisce
> un `router`. È scrivendo quel test che è venuto fuori il `Router` inutilizzato che
> `errors.py` si portava dietro.
>
> Confronti per **identità**, non per `Router.name`: solo `Router(name=...)` dà un nome
> leggibile, e questi sono costruiti nudi (`.name` è un id esadecimale).
>
> `ROUTERS` contiene **singleton di modulo** e aiogram rifiuta di attaccare un router a un
> secondo parent: un test che chiama `register()` con quelli veri li lega per sempre a un
> Dispatcher buttato via e rompe la registrazione dell'app in qualunque test successivo. Per
> questo il test di `register` usa router usa-e-getta.

`group_events.router` (gestione migrazioni chat + `chat_member`/`my_chat_member`) ha filtri su tipi
di update disgiunti dagli altri router → ordine indifferente; registrato per primo per chiarezza.
`allowed_updates=dp.resolve_used_update_types()` auto-iscrive `chat_member`/`my_chat_member` perché
esistono gli handler.

`common.router` contiene anche il catch-all finale delle callback. I filtri `CallbackData`
rifiutano prima dell'handler un payload malformato o proveniente da una tastiera di un deploy
precedente; il catch-all ferma comunque lo spinner con un messaggio breve e logga a `WARNING` il
payload. Il warning è portante: distingue un bottone legittimamente vecchio da un produttore la cui
azione non è più rivendicata da alcun filtro (§26).

### Contratto globale delle callback tipizzate

Le factory correnti vivono tutte in `handlers.callbacks`, deliberatamente senza import di
handler: tastiere, `event_types/` e altri producer possono costruire lo stesso contratto senza
creare dipendenze fra handler. Ogni producer esterno usa `.pack()` e ogni consumer riceve
l'oggetto gia' validato dal filtro `Factory.filter(F.action == ...)`; non si fa parsing di
`callback.data` negli handler. Un campo opzionale `None` conserva il suo segmento vuoto nel wire
format: non abbreviare mai un payload togliendo i `:`. Le uniche eccezioni a questa regola di filtro
sono i deny admin finali, che usano `F.data.startswith(f"{Factory.__prefix__}:")` per rifiutare
il prefisso senza copiarlo in una stringa. `common.router`, ultimo, risponde ai payload non gestiti.

| Factory (prefisso) | Campi | Wire `.pack()` con separatori vuoti |
| --- | --- | --- |
| `AdminCb` (`adm`) | `action`, `key: str \| None`, `item_id: int \| None` | `adm:home::`; `adm:users::2` |
| `ReportCb` (`rpt`) | `action`, `ref` | `rpt:status:<ref>` |
| `ModCaseCb` (`mc`) | `action`, `ref`, `version`, `arg` | `mc:view:<ref>:3:` |
| `ShopCb` (`shop`) | `action`, `key: str \| None` | `shop:list:`; `shop:exec:<key>` |
| `RulesCb` (`rules`) | `action` | `rules:accept` |
| `LeaderboardCb` (`lead`) | `action`, `board: str \| None` | `lead:close:`; `lead:show:<board>` |
| `AdminBetCb` (`admin_bet`) | `action`, `event_id: int \| None`, `option_id: int \| None` | `admin_bet:list::`; `admin_bet:event:<id>:` |
| `BetCb` (`bet`) | `action`, `seconds: int \| None` | `bet:close:`; `bet:window:<seconds>` |
| `BetEventCb` (`event`) | `action`, `event_id: int` | `event:view:<id>` |
| `BetOptionCb` (`bet_option`) | `action`, `event_id: int`, `option_id: int` | `bet_option:pick:<event>:<option>` |
| `BetAmountCb` (`bet_amount`) | `action`, `event_id: int`, `option_id: int`, `amount: int` | `bet_amount:pick:<event>:<option>:<amount>` |
| `BetCustomCb` (`bet_custom`) | `action`, `event_id: int`, `option_id: int` | `bet_custom:open:<event>:<option>` |
| `BetConfirmCb` (`bet_confirm`) | `action`, `event_id: int`, `option_id: int`, `amount: int` | `bet_confirm:place:<event>:<option>:<amount>` |
| `SchedCb` (`sched`) | `action`, `key: str \| None`, `item_id: int \| None` | `sched:cancel::`; `sched:del::<task>` |
| `EventCb` (`ev`) | `action`, `task_type: str \| None`, `item_id: int \| None` | `ev:home::`; `ev:item:<type>:<id>` |
| `PollCreateCb` (`evpt`) | `action` | `evpt:cancel`; `evpt:desc_skip`; `evpt:prize_default`; `evpt:prize_custom`; `evpt:prize_none`; `evpt:close_none`; `evpt:close_set` |
| `QuizNewCb` (`quiz_new`) | `action`, `key: str \| None`, `value: int \| None` | `quiz_new:cancel::`; `quiz_new:time_limit::<seconds>` |
| `GuessNewCb` (`guess_new`) | `action`, `key: str \| None`, `value: int \| None` | `guess_new:cancel::`; `guess_new:hint_at::<threshold>` |
| `GuessAliasCb` (`guess_alias`) | `action`, `round_id: int \| None` | `guess_alias:cancel:`; `guess_alias:add:<round>` |
| `GuessPlayCb` (`guess_play`) | `action`, `round_id: int \| None` | `guess_play:quit:`; `guess_play:resume:<round>` |
| `QuizEditCb` (`quiz_edit`) | `action`, `quiz_id: int \| None`, `index: int \| None` | `quiz_edit:noop::`; `quiz_edit:nav:<quiz>:<index>` |
| `QuizAnswerCb` (`quiz_ans`) | `action`, `quiz_id: int`, `question_id: int`, `option_id: int` | `quiz_ans:answer:<quiz>:<question>:<option>` |
| `QuizTryCb` (`quiz_try`) | `action`, `quiz_id: int`, `question_id: int \| None`, `option_id: int \| None` | `quiz_try:start:<quiz>::`; `quiz_try:answer:<quiz>:<question>:<option>` |

Questa architettura rende il limite Telegram di 64 byte verificabile al producer, sposta conversione
e validazione numerica nel filtro, e fa cadere wire form vecchie o malformate nel fallback invece
di lasciarle modificare stato o denaro. Le forme manuali rimosse non sono contratti correnti: la
fonte autorevole e' sempre una factory della tabella, non una concatenazione di stringhe.

Il tipo Pydantic `int` da solo non e' un contratto lessicale sufficiente: accetterebbe il segmento
wire `"1.0"` e lo convertirebbe in `1`. Per i campi numerici introdotti in A.1, un validatore
`before` replica invece il parser sostituito: tutti rifiutano `1.0`; i campi che usavano Python
`int()` mantengono `+1` e lo spazio ai lati, mentre `GuessAliasCb.round_id` e le coordinate
`QuizEditCb(action="nav")` mantengono `isdigit()` e li rifiutano. `GuessPlayCb.round_id` usa
storicamente `int()` (non `isdigit()`), quindi resta nel primo gruppo. Le factory pre-A.1
`SchedCb` e `EventCb` non cambiano contratto in questa tranche e richiedono un audit separato.

### 7.a Handler globale errori (`dp.errors`)

`dp.errors.register(errors.on_error)` in `main.py`, **dopo** `handlers.register(dp)`.
Implementato in **`handlers/errors.py`** (non in `main.py`, che è escluso dalla coverage —
così è testabile: `tests/unit/test_error_handler.py`). Sul **Dispatcher**, non su un router,
per coprire tutti i ~190 handler.

Cosa fa: logga tipo di update, `update_id` tecnico e classe dell'errore, poi risponde
all'utente (alert sulle callback). Esclude testo, dati callback, identificativi personali,
stringa dell'eccezione e traceback anche per gli errori benigni. La classe rimane nel
template per la deduplicazione degli alert (§26). Voti/inline senza messaggio vengono
registrati senza inviare DM all’utente. I test usano modelli aiogram reali, attraversano
`Dispatcher.feed_update` e verificano l'assenza di sentinelle sintetiche in log e alert.
Senza di esso un'eccezione non gestita lasciava il bot **muto** e, sulle callback, il bottone con lo
spinner appeso fino al timeout di Telegram.

Due scelte deliberate:
- **Nessun rollback della sessione.** `DbSessionMiddleware` apre con
  `async with async_session_maker()`: uscire dal blocco chiude la sessione e **scarta** la
  transazione non committata. Un rollback qui sarebbe codice morto, e opererebbe su una
  sessione che questa funzione non può nemmeno raggiungere.
- **Rumore benigno silenziato**: `message is not modified`, `query is too old`,
  `message to edit not found` sono normali in un bot a callback (ri-render di una tastiera
  identica, tap su un messaggio vecchio) e non dicono niente sul nostro codice → log a `debug`
  e nessun messaggio d'allarme all'utente, ma la callback viene comunque chiusa per fermare
  lo spinner. Aggiungere frammenti a `_BENIGN_FRAGMENTS`, mai un `except` a tappeto.

---

## 8. Filtri admin

```python
from aiogram import F
from aiogram.filters.command import Command

from filters.admin_filter import IsAdminFilter, IsAdminCallbackFilter
from handlers.callbacks import AdminBetCb

# Per comandi (Message)
@router.message(Command("credita"), IsAdminFilter())

# Per callback (CallbackQuery)
@router.callback_query(
    F.data.startswith(f"{AdminBetCb.__prefix__}:"), IsAdminCallbackFilter()
)
```

Entrambi delegano a **`is_admin(bot, user_id)`**: `True` se `user_id in settings.admin_ids`
**oppure** se è amministratore/creator Telegram del gruppo (`get_chat_administrators`, cache 300s,
**fail-closed** su errore API). Il gruppo interrogato è **`group_registry.get_group_id()`** (id
effettivo, §13) — **non** `settings.group_id` diretto, così dopo una migrazione pubblico↔privato
gli admin Telegram non perdono i poteri. Quindi **tutti gli admin del gruppo** hanno i poteri
bot-admin senza doverli elencare in `ADMIN_IDS`. Usare sempre `is_admin` per i check inline (non
`user.id in settings.admin_ids` diretto).

La firma è **`is_admin(bot: Bot | None, user_id: int)`**: ogni chiamante passa `message.bot` /
`callback.bot`, che aiogram tipizza opzionale. Il ramo `bot is None` è **esplicito** e ritorna
`False`. Prima funzionava comunque, ma solo perché l'`except Exception` di `_telegram_admin_ids`
inghiottiva l'`AttributeError` — cioè l'esito di un'**autorizzazione** dipendeva da un catch
incidentale: chi avesse restretto quell'except avrebbe cambiato le regole di accesso senza
accorgersene. Il fail-closed ora è dichiarato, non ereditato.

L'invalidazione cache è **automatica**: gli handler in
`handlers/group_events.py` chiamano `invalidate_admin_cache()` su promozioni/retrocessioni
(`chat_member`/`my_chat_member`) e migrazioni.

**Guardia "Tutti i membri sono amministratori".** Nei *gruppi base* legacy con quell'opzione attiva,
`get_chat_administrators` restituisce **ogni** membro come amministratore → senza difesa, *ogni*
utente diventerebbe bot-admin. `_telegram_admin_ids` confronta il numero di admin con
`get_chat_member_count`: se la lista admin copre **l'intero gruppo** (`≥3` membri e `admin ≥ totale`)
la lista è priva di autorità → viene **scartata**, restano admin **solo gli `ADMIN_IDS`** dell'.env
(con un `log.warning`). No-op per i gruppi normali, dove gli admin sono sempre un sottoinsieme
stretto. Fix per supergruppi: nessun impatto; per gruppi base: convertire in supergruppo o
disattivare l'opzione per riconoscere gli admin del gruppo.

**Gating a livello di router (obbligatorio per i router 100% admin).** I router interamente
admin — `schedule`, `events`, `admin`, `admin_dashboard`, `admin_betting`, `backup`,
`admin_moderation` — montano il
filtro alla radice del router, non solo sui singoli handler:

```python
router.message.filter(IsAdminFilter())
router.callback_query.filter(IsAdminCallbackFilter())
```

Motivo: gli handler guidati **solo dallo stato FSM** (input di un wizard, picker, run-at) non
ri-controllerebbero `is_admin`, e lo stato FSM **non ha TTL** (sopravvive in Redis/Memory). Senza
il gate di router, un admin che entra in un flusso e poi **perde i diritti** potrebbe portarlo a
termine (privilege escalation). Il gate di router chiude l'intera classe. I router **misti**
(`betting` con `/crea_scommessa` community, `quiz` con `QuizAnswerCb` pubblico) **non** possono
montarlo: lì ogni handler admin va gated singolarmente.

---

## 9. Deep-link pattern

Tutti i redirect gruppo → privato usano `?start=<payload>`.

| Payload | Handler | Destinazione |
|---|---|---|
| `segnala` / `ricorso` | `reports.report_start` / `common.cmd_start` | Ingresso riservato in DM prima del gate giochi |
| `help` | `common.cmd_start` | Mostra guida comandi |
| `spiega_<cmd>` | `common.cmd_start` → `help_content.render_command_or_hint` | Man page del comando `<cmd>` (dal bottone di `/spiega_comando` nel gruppo) |
| `manage_bets` | `common.cmd_start` | Apre pannello admin scommesse (`admin_betting._show_event_list`) |
| `admin` | `common.cmd_start` → `admin.show_admin_panel` | Apre il pannello admin (dashboard) |
| `create_trivianerd` (anche legacy `create_quiz`) | `common.cmd_start` → `quiz.start_quiz_creation` | FSM creazione Trivia Nerd (admin, re-check) |
| `create_poll` | `common.cmd_start` → `events.start_poll_creation` | FSM creazione sondaggio (**admin**, re-check in `cmd_start`) |
| `manage_trivianerd` (anche legacy `manage_quiz`) / `manage_guess` / `manage_sound` | `common.cmd_start` → `QuizType`/`GuessType(kind).render_list` | Elenco gestione admin di quel tipo (**admin**, re-check). È la landing di `/trivianerd`, `/guessTheGame`, `/soundQuest` dal gruppo — **non** più `admin` (che apriva l'intera dashboard) |
| `manage_twentyq` | `common.cmd_start` → `twenty_questions.cmd_gestisci_gioco_alduino` → `TwentyQuestionsType.render_list` | Gestione privata del gioco di Alduino, con verifica admin anche all'atterraggio |
| `tqh_<id>` | `common.cmd_start` → `twenty_questions.open_game_history` | Storico personale v2, solo privato, dopo il gate onboarding e prima di backfill e uscita da Guess/Sound |
| `trivianerd_<id>` (anche legacy `quiz_<id>`) | `common.cmd_start` → `quiz.start_quiz_session` | Gioca/riprendi Trivia Nerd in privato, senza riavviare timer o progressi |
| `guess_<id>` | `common.cmd_start` → `guess.start_guess_session` | Gioca un round Guess The Game in privato |
| `sound_<id>` | `common.cmd_start` → `guess.start_guess_session` | Gioca un round Sound Quest in privato |
| `programma` | `common.cmd_start` → `schedule.start_schedule_flow` | FSM programmazione evento (admin) |
| `programmati` | `common.cmd_start` → `schedule.cmd_programmati` | Elenco/gestione task (**admin**, re-check, solo privato) |
| `shop_<group_id>` | `common.cmd_start` → `shop.start_shop_private` | Catalogo Locanda (cosmetici + menù) |
| `create_bet` | `common.cmd_start` → `betting.start_bet_creation` | FSM creazione scommessa |
| `bet_custom_<e>_<o>` | `common.cmd_start` → `betting.start_custom_amount` | FSM importo custom |
| `bet_<event_id>` | `common.cmd_start` → `betting.start_bet_view` | Dettaglio evento |
| `saldo` | `common.cmd_start` → `economy.show_saldo` | Saldo personale (back-compat: usato dal fallback `/daily`) |
| `storico` | `common.cmd_start` → `economy.show_storico` | Storico movimenti (redirect privacy) |
| `profilo` | `common.cmd_start` → `common.show_profilo` | Profilo personale (back-compat) |
| `traguardi` | `common.cmd_start` → `badges.show_traguardi` | Trofei personali (redirect privacy) |
| `daily` | `common.cmd_start` → `economy.show_saldo` | Fallback `/daily` da gruppo (DM fallito) |
| `scommesse` | `common.cmd_start` → `betting.show_events_private` | Lista scommesse aperte (redirect privacy) |

`/profilo` e `/saldo` sono **pubblici**: rispondono in chiaro anche nel gruppo (decisione di
prodotto — il saldo è visibile a tutti), con l'**anti-flood "sostituisci"** di `utils/static_reply`
(§14, una sola risposta viva per utente+comando). `/profilo` **non** mostra mai il Telegram ID
(resta esclusiva del dossier admin `/info`). I comandi che mostrano **dati personali** ancora
**redirezionati** in privato (`handlers/_privacy.redirect_to_private`, bottone deep-link) sono
`/storico`, `/traguardi`, `/locanda`, `/classifiche`, **`/scommesse`**. `/daily` riscuote subito in
gruppo con un **ack minimale** e manda i dettagli (streak/XP/rank) via **DM best-effort**.

> **`/scommesse` è privato** (dalla revisione privacy): la lista marca con «✅ Hai già scommesso»
> gli eventi su cui *chi ha lanciato il comando* ha puntato. In gruppo quel messaggio è leggibile da
> tutti — inclusi utenti che non hanno mai scommesso — quindi era un leak di dati personali. La
> vecchia `betting_kb.get_group_events_keyboard` (bottoni URL con le spunte, postati nel gruppo) è
> stata **rimossa**; il ramo privato vive in `betting.show_events_private`, condiviso fra il comando
> e il deep-link `scommesse`.

I flussi di **creazione eventi** (quiz/sondaggio/scommessa) sono **solo in privato**: nel gruppo i
comandi (`/crea_trivianerd`, `/sondaggio`, `/crea_scommessa`) rispondono con un bottone deep-link e **non**
avviano la FSM lì (mai prompt/input nel gruppo dove chiunque può leggere o interferire). Poiché
`common.router` è **pubblico**, **ogni** landing deep-link admin in `cmd_start` (`admin`, `eventi`,
`create_trivianerd`/`create_quiz`, `create_poll`, `programma`, `manage_bets`, `backup`/`esporta`) **ri-verifica
`is_admin`**: il filtro del comando d'origine non si propaga al deep-link, che un non-admin potrebbe
costruire a mano. (`create_bet` resta pubblico per design, §16.)

`cmd_start` mantiene onboarding, backfill del trofeo, uscita dalla modalità Guess
e menu iniziale. Il dispatch è diviso in quattro helper nello stesso modulo:
giochi/offerte, ingressi admin, navigazione personale e link scommesse. Le
destinazioni admin sono whitelist esplicite di payload, raggruppate per firma
(sessione DB oppure FSM); un solo gate verifica i permessi a ogni atterraggio,
prima di chiamare qualsiasi destinazione. Le funzioni vengono risolte a runtime,
non memorizzate tra le richieste. Alias storici, argomenti, controlli membership,
privacy e transazioni restano di competenza delle destinazioni esistenti.

---

## 10. Betting — payout Twitch-style

L'intero pool viene redistribuito ai vincitori **proporzionalmente** al loro bet individuale.

```
payout_i = floor((bet_i / total_winning_pool) * total_pot)
leftover  → al biggest winner (evita monete perse per arrotondamento)
```

Implementato in `services/bet_service.py::resolve_event`.
La preview (stima) per l'utente nella schermata di conferma usa la stessa formula applicata sul pool simulato *dopo* il suo bet.

Le callback del flusso giocatore sono factory tipizzate in `handlers.callbacks`, sempre
costruite con `.pack()`: `BetCb(action, seconds: int | None = None)` (`bet`) per
annullamento, finestra, indietro e chiusura; `BetEventCb(action, event_id)` (`event`),
`BetOptionCb(action, event_id, option_id)` (`bet_option`), `BetAmountCb(action, event_id,
option_id, amount)` (`bet_amount`), `BetCustomCb(action, event_id, option_id)`
(`bet_custom`) e `BetConfirmCb(action, event_id, option_id, amount)` (`bet_confirm`).
Le azioni sono rispettivamente `cancel_creation|cancel_yes|cancel_no|window|window_custom|back|close`,
`view`, `pick`, `pick`, `open`, `place`; i filtri scartano i campi numerici malformati
prima dell'handler. Per `window`, un segmento `seconds` vuoto risponde senza creare, programmare,
inviare messaggi o mutare la FSM: solo l'intero `0` e' la scelta esplicita «illimitata». Il controllo
business `amount <= 0` resta nel consumer del preset.

---

## 10.a Premio giornaliero (`/daily`)

`services/economy_service.py::claim_daily` — **una riscossione per giorno di calendario**, con
reset a **mezzanotte locale** (non 24h rolling, che faceva slittare l'orario di giorno in giorno
finché l'utente sbatteva contro la mezzanotte e perdeva la streak senza colpa).

Due regole **in AND**:

1. **Nuovo giorno locale** rispetto all'ultima riscossione (mezzanotte in `scheduler_timezone`).
2. Almeno **`settings.daily_min_hours`** (default 6) dall'ultima riscossione.

La (2) esiste **solo** per impedire il doppio claim 23:59 → 00:01: **non** è una via alternativa.

> ⚠️ **Regola di implementazione.** Le due condizioni sono espresse come **una sola soglia**
> `next_allowed = max(next_local_midnight(last), last + daily_min_hours)` e mai come due booleani:
> un `or` al posto dell'`and` trasformerebbe il gap minimo in "riscuoti ogni 6 ore". Con il `max()`
> l'AND è **strutturale** e non si può sbagliare. La stessa soglia dà i secondi residui
> dell'errore `DailyAlreadyClaimedError` (mai `24h - elapsed`).
>
> Nella `WHERE` le stesse due regole sono riscritte come **istanti fissi**, che è ciò che le fa
> stare in una sola `UPDATE` condizionale (una soglia derivata da `last` non ci starebbe, §22):
> `now >= next_local_midnight(last)` ⟺ `last < daytime.local_midnight(oggi)`, e
> `now >= last + daily_min_hours` ⟺ `last <= now - daily_min_hours`. Lo streak si decide con un
> `CASE` nella `SET`, che vede i valori **precedenti** della riga. Equivalenze verificate una per
> una, giorni di cambio ora inclusi (`tests/unit/test_daytime.py`).

**Invariante:** `daily_min_hours < 24` ⇒ il gap non può mai costare un giorno. Il claim più tardi
possibile (23:59) sblocca alle 05:59 del giorno dopo, sempre dentro quel giorno.

**Streak:** prosegue **solo se la riscossione precedente è di *ieri*** (giorno locale); saltare un
giorno intero la azzera a 1. (Un secondo claim nello stesso giorno non arriva mai al calcolo.)

Il "giorno" viene da **`utils/daytime`**, unica fonte di verità condivisa con il tetto XP
giornaliero (§12.1): timestamp salvati naive-UTC, confronti fatti sul giorno **locale**, DST
gestito da `zoneinfo`. Calcolare il giorno in UTC farebbe scattare il reset all'01:00/02:00 italiane.

Due funzioni, complementari: **`next_local_midnight(stamp)`** = quando finisce il giorno di
`stamp` (soglia derivata da una riga), **`local_midnight(day)`** = quando *apre* un giorno di
calendario (istante fisso, confrontabile con una colonna in SQL). La seconda è quella che permette
di scrivere il reset giornaliero come una `WHERE`; la prima è espressa in termini della seconda,
così la logica DST sta in un posto solo.

---

## 11. Locanda — cosmetici + consumabili

File: `services/shop_service.py` (cosmetici) · `services/consumable_service.py` (consumabili) ·
handler `handlers/shop.py` · kb `keyboards/shop_kb.py`

Il vecchio "negozio" è ora **La Locanda del Drago**: comando **`/locanda`** (alias nascosto
`/negozio`, deep-link `shop_<chat_id>` invariato). Due sezioni nello stesso pannello inline
(`ShopCb(action="home").pack()`, cioè `shop:home:`): **🏷️ Personalizzazioni** (cosmetici) e
**🍖 Menù della Locanda** (consumabili),
più **🎒 Dispensa** (inventario). In gruppo fa **redirect** in privato (il catalogo svela il
saldo dell'apertore). Niente item di moderazione (rimossi: erano grief).

### 11.b Consumabili (cibi/bevande) — `consumable_service`

Acquisto **ripetibile** (non idempotente, a differenza dei cosmetici): spende CoInn, logga una
riga `ShopPurchase` (`group_id=0`, `success=True`) e accumula la **dispensa** dell'utente
(mostrata sul profilo). **Nessun permesso Telegram, nessun vantaggio nei giochi**.
`purchase_counts` resta il COUNT storico per i trofei, immutabile dopo regali/consumi.
Le scorte correnti usano `TavernItem`: una unità per `ShopPurchase.id`, proprietario e
`consumed_at`. Una riga assente significa vecchia scorta, ancora disponibile al compratore.
Non servono backfill massivi: primo uso/trasferimento prende un lock sulla **colonna** della
riga acquisto, materializza l'unità se assente, poi UPDATE SQL condizionale su proprietario e
`consumed_at IS NULL`. Tutti gli writer rispettano `purchase → item`; mai cancellare acquisti
o assegnare trofei d'acquisto al destinatario. `stock_summary` aggrega quantità e prima unità
in una query; UNION ALL di due insiemi disgiunti (legacy/owner corrente) usa gli indici utente,
non un filtro COALESCE su tutti gli acquisti. Nessuna colonna su `User`.
Flusso: `ShopCb(action="menu").pack()` (`shop:menu:`) →
`ShopCb(action="cat", key=<key>).pack()` (`shop:cat:<key>`) → `ShopCb(action="cbuy",
key=<key>).pack()` (`shop:cbuy:<key>`) → `ShopCb(action="cexec", key=<key>).pack()`
(`shop:cexec:<key>`) (debit con lock wallet → `record_consumption` → **flush** → milestone check →
commit). Il **flush prima del milestone check** è obbligatorio (autoflush off: la query dei
conteggi non vedrebbe l'INSERT pendente). Catalogo CSV `consumables.csv` +
`consumable_categories.csv` (§12.2).

### 11.c Offerte e consumazione reale

`handlers/tavern.py` e `services/tavern_service.py` aggiungono `/offri` in risposta a un
membro del gruppo effettivo: no self, bot o identità anonime; entrambi registrati.
`TavernOffer` conserva mittente/destinatario, token personale, scadenza, selezione congelata,
costo, unità e ricevuta. UNIQUE `(group_id, request_message_id)` deduplica l'update.
Deep-link `offri_<token>` riconvalida identità/gruppo; callback `TavernCb` solo riferimenti
numerici, sotto 64 byte anche con chiavi catalogo lunghe. Scelta/conferma/cancellazione e
dispensa sono private; il gruppo non vede mai il saldo.

`draft → prepared → delivered` oppure cancellazione; selezione immutabile dopo `prepared`.
Scadenza 10 minuti verificata all'uso (anche **dopo** l'attesa sui lock), massimo 5 pendenti,
un'offerta consegnata al minuto per mittente, persistente e non aggirabile con altri draft.
Conferma: membership Telegram fresca fail-closed, poi `offer → User/Wallet ordinati →
purchase → item`. Lock root con letture di colonne, mai fidarsi della identity map.
Regalo da scorta = trasferimento senza spesa; nuovo acquisto = debit + acquisto + trasferimento
+ trofei del compratore + stato ricevuta nella **stessa transazione**, commit dell'handler.
Prezzo cambiato dal catalogo? Rifiuta e richiede una nuova conferma. Errori => rollback;
nessun commit nei service. Il campo `LedgerEntry.reference_id` è FK a `betting_events`,
quindi un ID offerta **non** va mai scritto lì: la ricevuta conserva il riferimento proprio.
Anche i normali acquisti cosmetici/consumabili prendono `User → Wallet` prima del debit:
update del tag e FK dei trofei non devono invertire l'ordine rispetto ai regali.
ACK del pulsante di conferma prima delle chiamate membership; eventuali errori successivi
arrivano in DM, senza provare a rispondere a una callback Telegram ormai scaduta.

Annuncio Telegram solo post-commit; se fallisce il destinatario possiede comunque l'oggetto.
«Le mie offerte» riprende le ultime 10 ricevute e permette di ritentare **solo l'annuncio**.
Claim SQL con lease 60s + fence sul timestamp e `message_id`: niente publisher simultanei
e nessun nuovo addebito. Rete con timeout 10s; crash tra send e salvataggio può lasciare una
card duplicata dopo retry, **mai un secondo regalo** (limite Telegram già accettato altrove).
Solo destinatario + gruppo + ID messaggio/unità corrispondenti possono usare i bottoni pubblici.
Conservare non consuma; bere/consumare fa CAS sull'unità precisa, quindi il replay non prende
la successiva. Scorte paginabili, nessun reset FSM; scorte e consumi non dipendono da Redis o LLM.
Nuove tabelle via `create_all`, incluse nell'export metadata. Nessuna modifica a premi/XP,
salvo i normali trofei dell'acquisto effettivo. Le vecchie scorte rimangono disponibili.

Gli annunci della Locanda usano `mention_many(prefer_name=True)`: nome visibile
cliccabile, fallback a username/«giocatore» per nomi vuoti/invisibili; il rendering
delle menzioni negli altri sottosistemi non cambia. Il destinatario è in apertura
della card, non soltanto in fondo alla frase con il solo username.
Solo il vincitore del CAS `consume_unit` entra nel feedback post-commit: popup
modale, stato consumato nella card (senza bottoni) e poi reazione facoltativa.
`consumed_by` legge colonne reali, senza materializzare scorte o mutare lo storico;
la consumazione privata aggiorna solo l'eventuale ultima ricevuta già pubblicata
per quell'unità/destinatario/gruppo, mai annunci privati o vecchi proprietari.
Il publisher ricontrolla lo stato dopo aver salvato l'anchor: una consumazione
durante il primo invio non lascia la nuova card con bottoni ormai inutilizzabili.
Nessun consumo viene annullato se popup/edit/AI falliscono.

`tavern_reactions.generate_reaction` riusa `generate_completion(tier="light")`,
80 token di output e massimo 180 caratteri/una riga. Payload solo nome e breve
descrizione del catalogo; mai chat, identità, saldi o storico. Stesso budget,
prezzi/privacy/breaker del gateway, nessun retry paid. Un throttle sincrono per
utente (60s, amministratori inclusi) ammette la chiamata prima del primo await;
è una protezione in memoria contro spam, non un cap finanziario. Il cap durevole
rimane nel ledger AI. Il replay perde il CAS e non entra mai nella generazione;
una cancellazione non viene trasformata in retry. Senza key, budget o risposta
utile, fallback locale. Stato/card locale precedono l'AI; nessun job AI viene
recuperato dopo restart. Se la card pubblica non è modificabile non si spende.
Il testo AI viene escapato nella card; in privato è inviato con `parse_mode=None`.
Nessun nuovo post gruppo: si edita la card del regalo, mentre i consumi personali
ricevono il commento solo nel proprio privato. Non è una corsia conversazionale.

Questa è la prima tranche della Locanda sociale. Scene di coppia, ricette segrete e ricordi
sono pianificati separatamente; **non** ancora attivi. Nessun evento natalizio incluso.

> **Anti-collisione chiavi**: consumabili `cons_*`, cosmetici `tag_*` — condividono
> `shop_purchases.item_key` ma i registry sono disgiunti, quindi `has_cosmetic` e
> `consumable_service.purchase_counts` (filtrato sulle chiavi consumabili) non si incrociano mai.

### 11.a Cosmetici — `shop_service`

Il negozio vende **cosmetici** (tag/titoli), **non** azioni di moderazione. I vecchi item
mute (`mute_user/mute_admin/mute_random`) e tutto il flusso target sono stati **rimossi**:
erano un vettore di grief. Catalogo da CSV via `catalog_loader` (§12.2):

```python
COSMETICS: dict[str, CosmeticItem]  # = catalog_loader.get_cosmetics()
# CosmeticItem(key, name, tag_text, emoji, price)
```

**Solo in privato:** in gruppo il catalogo esporrebbe il saldo dell'apertore a tutti (e i bottoni
inline agiscono su chiunque clicchi), quindi `/locanda` in gruppo fa **redirect** con bottone
deep-link `?start=shop_<chat_id>` (`redirect_to_private`, §9); in privato `_show_home` mostra le due
sezioni. `start_shop_private` (deep-link) chiama `_show_home`.

### Flow acquisto

Le callback della Locanda sono `ShopCb` (`handlers.callbacks`), con prefisso `shop`,
campi `action: str` e `key: str | None`. Ogni tastiera le costruisce con
`ShopCb(...).pack()` e il router le filtra con `ShopCb.filter(F.action == ...)`;
gli handler che usano una chiave rifiutano il valore assente con `answer()` e
ritorno immediato.

```
/locanda → privato: _show_home (sezioni) · gruppo: redirect deep-link
shop:home: → landing · shop:list: → catalogo cosmetici · shop:menu: → categorie consumabili · shop:pantry: → dispensa
shop:buy:<key>  → idempotenza (già posseduto? alert) → balance check → conferma + anteprima tag
shop:exec:<key> → debit (lock wallet) → re-check idempotenza SOTTO LOCK → record_purchase (no-commit) → apply_cosmetic → commit
shop:cbuy:<key> → balance check → conferma (consumabile, ripetibile)
shop:cexec:<key> → debit (lock wallet) → record_consumption → flush → milestone check → commit
shop:owned:     → alert "già posseduto" · shop:list:/shop:menu:/shop:home: → naviga · shop:close: → elimina
```

Il re-check di `has_cosmetic` **dopo** il debit (che prende il lock di riga del wallet) chiude la
race di doppio acquisto concorrente: se nel frattempo un altro exec ha già applicato il cosmetico,
`rollback()` + alert (mai doppio addebito).

### Tag multipli (switch + combina)

Un utente può tenere **più tag attivi insieme** (cambiare tra i posseduti e combinarli), fino a
`settings.max_active_tags` (default 3, alzabile). Modello: `User.active_tags_json` = lista JSON
ordinata di `item_key`; `User.cosmetic_tag` resta come **fallback legacy** single-tag tenuto in sync.

- `shop_service.toggle_tag(session, uid, key, max_active)` → `activated`/`deactivated`/`cap`/`notowned`
  (verifica possesso + rispetta il cap, no-commit).
- `shop_service.render_active_tags(user)` → stringa flair (chiavi risolte via catalogo, concatenate);
  fallback al `cosmetic_tag` legacy se la lista attiva è vuota. **Tutto il rendering** (profilo §,
  traguardi, dossier admin, **classifiche**) passa di qui.
- `ensure_active_seeded` migra al volo il vecchio `cosmetic_tag` nella lista attiva alla prima apertura
  dello switcher (`ShopCb(action="tags").pack()`, `shop:tags:` → toggle
  `ShopCb(action="tag", key=<key>).pack()`, `shop:tag:<key>`). Nessuna migrazione DDL di backfill
  richiesta.

### Invarianti di sicurezza shop (anti-grief / anti-escalation)

- Il tag è **solo cosmetico** (`User.cosmetic_tag`, mostrato sul profilo) → **nessun permesso Telegram**, nessuna escalation.
- Cosmetici da **lista curata CSV** (mai testo libero) → niente impersonazione.
- Ogni acquisto **debita e applica solo a `callback.from_user.id`** ed è **idempotente** (`has_cosmetic` blocca il ri-acquisto) → nessun utente può intaccare un altro, anche col catalogo condiviso in gruppo.
- `record_purchase` ora è **no-commit** (atomico con debit+apply nel commit del handler); `ShopPurchase` riusata per audit (item_key = chiave cosmetico, group_id=0).

---

## 12. Trofei (badge con rarità)

File: `services/badge_service.py` · handler `handlers/badges.py`

I "traguardi" sono **Trofei** stile PlayStation: il modello `Badge` ha una colonna
**`rarity`** (`bronze | silver | gold | platinum`, vedi `RARITY_ORDER`/`RARITY_LABELS`).
Catalogo **CSV-driven** (§12.2): `sync_trophies(session, rows=None)` fa **upsert per slug**
(insert se manca, aggiorna i campi `_SYNC_FIELDS` se esiste); `seed_badges` = `sync_trophies`
coi default. Catalogo default (9 trofei) in `catalog_loader.DEFAULT_TROPHIES`.

**Motore condizioni — data-driven (`check_and_award_milestones`).** Niente catena `if/elif`
sparsa: un **dispatch** di valutatori per `condition_type`, con aggregati calcolati **lazy** (una
sola query ciascuno, solo se un candidato la richiede). Tipi supportati (vedi
`catalog_loader.TROPHY_CONDITIONS`):

| `condition_type` | sorgente | `condition_param` |
|---|---|---|
| `onboarding`·`balance`·`daily_streak`·`bets_won`·`transfers_made`·`xp` | `User`/`Wallet` | — |
| `item_purchases` | conteggi consumabili (`consumable_service.purchase_counts`) | key consumabile `cons_*` |
| `category_purchases` | somma conteggi categoria | key categoria |
| `shop_purchases` | totale consumabili acquistati | — |
| `podium_count` / `first_place_count` | `progress_service.podium_counts` (tabella `game_podiums`) | game key (`trivia`·`guess`·`sound`, `None`⇒`any`) |
| `collection` | possesso di altri trofei | **slug prerequisiti separati da `;`** |

La colonna **`Badge.condition_param`** (String(128), nullable) scopa le condizioni parametriche;
`condition_value` resta la soglia numerica (per `collection` è `None`). **Pass a punto fisso**: una
`collection` può sbloccarsi nello stesso giro dell'ultimo prerequisito (il loop ricalcola gli slug
posseduti finché stabile) → es. *Critico Gastronomico* (tutti i 12 bronzo del menù) e *Leggenda di
Dragons'Inn* (Critico + i 4 argento). Il "Platino" classico resta un `xp` ad alta soglia.

La resa **user-facing** passa da `badge_service.describe_condition(type, value, param)` (Italiano
leggibile, nomi item/categoria/gioco risolti dal registry — **mai** il gergo `type ≥ value`),
condivisa da `/catalogo_badge` e `/traguardi`. I counter capped vengono incrementati in:
- `daily_streak` → `economy_service.claim_daily()`
- `bets_won` → `bet_service.resolve_event()`
- `transfers_made` → `economy_service.transfer()`
- consumabili → `consumable_service.record_consumption` (Locanda, §11.b)
- podio → `progress_service.record_podium` (quiz `close_quiz` per `trivia`; `guess`/`sound` futuri)

`check_and_award_milestones` va chiamato dopo ogni azione che può sbloccare un trofeo, prima
del commit finale; **non committa**. `leaderboard_trophies(session)` ordina per numero di
trofei (tie-break XP).

> **I Trofei NON danno XP.** `Badge.xp_reward` resta solo come dato di "valore" mostrato a
> schermo (storicamente non era comunque applicato a `User.xp`). Gli XP arrivano solo dalle
> sorgenti di §12.1 → niente cascata di sblocchi.

`/traguardi` mostra i trofei **raggruppati per rarità** + rango/tag correnti; `/catalogo_badge`
elenca tutto con rarità e condizione. Con il catalogo esteso (40+ trofei, ciascuno con la sua
condizione di sblocco) il corpo supera il **limite Telegram di 4096 caratteri** → entrambi i
comandi spezzano l'output in più messaggi via **`utils.text.chunk_blocks(blocks, sep)`** (packing
greedy che non taglia mai un blocco a metà, così nessun tag HTML viene spezzato). Vale per
**qualunque** listato che cresce coi dati (trofei, futuri elenchi): non fare mai
`message.answer("\n".join(...))` su una lista illimitata.

---

## 12.1 XP & progressione

File: `services/xp_service.py` — **unico** punto che muta `User.xp` (no-commit, §5).

```python
grant_xp(session, tg_id, amount, source, *, capped) -> XpGrantResult(granted, capped, new_rank, new_level, leveled_up)
set_xp(session, tg_id, value)          # admin: valore assoluto
airdrop_xp(session, amount)            # admin: +amount a tutti
level_for_xp(xp) -> LevelProgress      # livello + progresso (curva geometrica)
xp_to_reach_level(level) -> int        # XP cumulativi per il livello (inverso, usato da /lista_ranghi)
progress_bar(prog, width=6) -> str     # ▰▰▱▱ puro (no HTML), per il profilo
rank_for_level(level) -> Rank | None   # tier = max(min_level ≤ level), registry §12.2
rank_for_xp(xp) -> Rank | None         # tier via level_for_xp(xp).level
leaderboard_xp(session, limit=None)   # tutti; limite solo se richiesto esplicitamente
```

**Livelli (GTA-style):** la progressione mostrata all'utente è un **livello numerico**, non l'XP
grezzo. Il costo per salire dal livello `n` a `n+1` è `round(xp_level_base · xp_level_growth^(n-1))`
(default 100 · +15%). `level_for_xp` itera (la curva cresce in fretta: poche decine di iterazioni).
I **nomi rango** (`Rank`, §12.2) sono **tier keyed per livello** (`min_level`, CSV-driven) e si
mostrano accanto al livello (`⚡ Livello N · 🎖️ Tier`). Sito di display utente: `/profilo`,
`/traguardi`, `/classifiche` (board ⚡ = livelli) — **mai** l'XP totale grezzo; le view admin
(`/info`, dashboard, `/lista_ranghi`) lo mostrano per diagnostica.

**Sorgenti XP** (`XpSource`) — **premiano la partecipazione, non solo la vincita**:

- `quiz` (evento, **non capped**, in `quiz_service._grant_xp`): a **tutti** quelli che hanno
  risposto ad ≥1 domanda `quiz_xp_participation`; `+quiz_xp_per_correct` per risposta corretta;
  ai primi 3 del podio un bonus `quiz_xp_podium_first/second/third`.
- `bet_placed` / `bet_won` (evento, **non capped**): `xp_per_bet_placed` quando si **piazza** una
  scommessa (una volta per evento — `place_bet`); `xp_per_bet_won` extra ai **vincitori** (`resolve_event`).
- `poll_vote` (evento, **non capped**, in `poll_service.pay_voters`): `poll_reward_xp` a **ogni
  votante** di un sondaggio con premio, pagato alla chiusura insieme a `poll_reward_coins` (§18.2).
- `twentyq` (evento, **non capped**): 10 XP a ogni partecipante con almeno un turno valido del gioco
  segreto v2, su vittoria, scadenza o chiusura admin; non dipende dalla vincita.
- `daily` (**capped**) — `xp_per_daily_claim`.
- `admin_grant` / `admin_airdrop` (**non capped**) — `/dai_xp`, `/set_xp`, Airdrop XP dashboard

**Tetto giornaliero** (anti-farm): le sorgenti `capped=True` accreditano al massimo
`xp_daily_participation_cap` per utente al giorno, contato in `User.xp_today`/`xp_today_date`
(reset automatico al cambio data). Il "giorno" è quello **locale** di `utils/daytime`
(mezzanotte in `scheduler_timezone`), lo **stesso** confine del `/daily` (§10.a): nel bot
esiste **una sola** nozione di giorno. Gli **eventi admin** (quiz e scommesse) sono uncapped
perché curati e non spammabili (1 sola scommessa per evento, quiz aperti dall'admin).

**Rank-up / level-up:** `grant_xp` ricalcola tier e livello; restituisce il **tier-up** in
`new_rank` (+ aggiorna `User.rank_slug`) e il **level-up** in `new_level`/`leveled_up` (derivato,
nessuna colonna). Gli handler `/daily`, `/dai_xp` annunciano entrambi.

**Regola d'oro:** nessun handler deve fare `user.xp += …` direttamente — sempre via `xp_service`.

### Classifiche — `handlers/leaderboard.py`

Comando utente `/classifiche` con switcher inline `LeaderboardCb(action: str, board: str | None
= None)`, prefisso `lead`: `show` trasporta una board `coins|xp|trofei`, `close` non ne
trasporta una. I wire payload sono `lead:show:<board>` e `lead:close:`; tastiere e filtri usano
sempre `.pack()` / `LeaderboardCb.filter(F.action == ...)`. `render_board` è riusato anche dalla
dashboard con `AdminCb(action="lead_board", key=<board>).pack()`
(`adm:lead_board:<board>:`). Board: 💰 `admin_service.leaderboard`, ⚡ `xp_service.leaderboard`, 🏆
`badge_service.leaderboard_trophies`.

Tutte le query di classifica hanno `limit=None` di default (un limite esplicito resta
supportato). Nessun top 10 implicito; parità stabilizzate con `User.tg_id` come ultimo
criterio. I trofei continuano a includere solo chi ne possiede almeno uno.
`render_board` produce il testo completo; `render_board_page` lo suddivide solo se
necessario per Telegram. I tab pubblici `lead:*` restano compatibili; la navigazione
usa `LeaderboardPageCb(board, page)` (`lead_page:*`). La dashboard riusa le stesse
pagine con `AdminCb(action="lead_board", key=board, item_id=page)`. Indici scaduti
vengono limitati all'intervallo esistente, board sconosciute non interrogano il DB.
Il comando admin `/classifica` e i risultati finali Trivia/Guess/Sound inviano tutte
le parti in sequenza. `utils.text.chunk_html_lines` mantiene righe/tag HTML integri
anche con nomi multilinea e conta unità UTF-16; il margine di 3900 lascia spazio alla
numerazione delle pagine. Nomi delle classifiche evento risolti in batch con
`handlers._mentions.mention_many`, non con una query per giocatore. Premi, soli
finisher Trivia e inclusione dei non-risolutori Guess/Sound restano invariati.

---

## 12.2 Cataloghi CSV (catalog_loader)

File: `services/catalog_loader.py` — carica **trofei**, **ranghi**, **cosmetici**, **consumabili**
e **categorie consumabili** da CSV nella dir `settings.catalog_dir` (default `data/`), **una sola
volta all'avvio** (riavvio per applicare le modifiche). Template in `catalogs/*.example.csv` +
`catalogs/README.md`.

- `load_trophies()/load_ranks()/load_cosmetics()/load_consumables()/load_consumable_categories()` —
  puri, **validano** le righe, **saltano e loggano** quelle malformate, e in caso di file
  assente/vuoto **fanno fallback ai default Python**
  (`DEFAULT_TROPHIES/RANKS/COSMETICS/CONSUMABLES/CONSUMABLE_CATEGORIES`) → il bot parte sempre,
  anche a freddo/nei test. `load_trophies` legge la colonna opzionale `condition_param` (assente ⇒
  back-compat); i tipi *item/category/collection* senza param vengono scartati.
- `init_registries(catalog_dir=None)` (chiamata in `main()`) popola i registry in-memoria
  `_ranks`/`_cosmetics`/`_consumables`/`_consumable_categories`; accessori
  `get_ranks()/get_cosmetics()/get_consumables()/get_consumable_categories()`. I **ranghi non hanno
  tabella** (tier keyed per **`min_level`** nel CSV `ranks.csv` — colonna cambiata da `min_xp`; il
  livello deriva dagli XP via la curva §12.1); **cosmetici e consumabili** neppure (registry
  in-memoria, acquisto loggato in `ShopPurchase`; la dispensa è derivata dai conteggi).
- `main()` chiama `badge_service.sync_trophies(session)` (trofei → DB) + `catalog_loader.init_registries()` e logga i conteggi.

**Per personalizzare:** copia `catalogs/*.example.csv` in `data/` (senza `.example`), edita, riavvia.

---

## 13. GroupMemberMiddleware & group_registry (id gruppo effettivo)

**Bug della migrazione (risolto):** rendere pubblico un gruppo base lo converte in **supergruppo
con un nuovo chat id** → `settings.group_id` (dalla `.env`) diventa stale e admin/membership si
rompono. Soluzione: **mai leggere `settings.group_id` a runtime** — usare
**`services/group_registry.get_group_id()`** (id effettivo in-memoria, fallback a `settings`).

- `group_registry.load(session)` (chiamato in `main()` allo startup) ripristina l'override
  persistito nella tabella `bot_state`, **a meno che** l'operatore non abbia cambiato `GROUP_ID`
  nella `.env` (in quel caso scarta l'override e pulisce le righe). `record_migration(session, old,
  new)` aggiorna l'id effettivo e persiste (no-commit, §5); `set_runtime_group_id(id|None)` per
  test/handler.
- `handlers/group_events.py` intercetta `migrate_to_chat_id`/`migrate_from_chat_id` (→
  `record_migration` + commit + invalidazione cache admin/membership) e `chat_member`/
  `my_chat_member` (→ invalida membership per quell'utente, admin cache su promozione/retrocessione).
  Gli update `chat_member` arrivano **solo se il bot è admin del gruppo**; altrimenti degrado al TTL.
- **Rete di sicurezza**: `group_registry.send_group_message(bot, session, …)` cattura
  `TelegramMigrateToChat` dall'API, registra la migrazione e ritenta (usato da `open_quiz`,
  `close_quiz`, scheduler `execute_task` per gli annunci di gruppo).

`GroupMemberMiddleware`:
- Attivo solo se `group_registry.get_group_id() != 0`
- Bypassa update del gruppo (chat.type != "private")
- Cache per-utente TTL 300s → `invalidate_cache(user_id)` su join/leave (da `group_events`),
  `invalidate_all()` su migrazione; prune lazy delle entry scadute oltre 4096 chiavi
- Fail **open** in caso di errore API (non blocca utenti se il bot è rimosso dal gruppo)

---

## 14. Rate limiting

`RateLimitMiddleware`: max 12 chiamate in 10 secondi per utente (sliding window in-memory).
Si applica a tutti gli update: `Message` e `CallbackQuery`. Il dict per-utente è **prunato**: la
chiave si rimuove quando la finestra si svuota + sweep periodico ogni 512 chiamate (no crescita
illimitata con tanti utenti).

### Anti-flood comandi statici di gruppo (`utils/static_reply`)

Oltre al rate-limit globale, i **comandi statici** che ora rispondono **in chiaro nel gruppo**
(`/profilo`, `/saldo`, la vista non-admin di `/trivianerd`, il bottone-guida di `/comandi`) usano
`utils.static_reply.reply_static(message, text, bucket, **kwargs)`: strategia **"sostituisci il
precedente"** — tiene una mappa `(chat_id, user_id, bucket) → message_id` e, prima di inviare la
risposta nuova, **cancella** quella precedente del bot per quella chiave (best-effort) ⇒ **una sola
copia viva** per utente+comando, niente muro di duplicati. Solo nei gruppi (in privato risponde e
basta); cancella **solo le risposte del bot**, mai i messaggi-comando dell'utente. Mappa **prunata**
a soglia. Davanti c'è un **cooldown leggero silenzioso** `utils.cooldown.ready(...)`
(`command_cooldown_seconds`, admin esenti): entro la finestra la ripetizione è ignorata **senza**
aggiungere altro rumore (la risposta fresca è già lì).

---

## 15. FSM states attivi

| State | File | Descrizione |
|---|---|---|
| `BetCreationStates.waiting_for_title` | `handlers/betting.py` | |
| `BetCreationStates.waiting_for_description` | `handlers/betting.py` | |
| `BetCreationStates.waiting_for_options` | `handlers/betting.py` | |
| `BetCreationStates.waiting_for_window` | `handlers/betting.py` | finestra puntate: `BetCb(action="window", seconds=<sec>)`/♾️ (`seconds=0`)/✏️ `BetCb(action="window_custom")` → crea l'evento |
| `BetCreationStates.waiting_for_window_custom` | `handlers/betting.py` | durata custom (`schedule_service.parse_duration`, 30m/2h/1d) |
| `BetCustomAmountState.waiting_for_amount` | `handlers/betting.py` | |
| `QuizCreationStates.*` | `handlers/quiz/creation.py` | creazione quiz: title→desc→**prize_mode**→{prize_first/second/third/consolation}→loop domande {text→options→correct→explanation}→**reviewing**. Callback `QuizNewCb` (`quiz_new`, campi `action`/`key`/`value`): azioni semplici, `time_limit(value=secondi)`, `randomize(key=q\|a\|both\|none)` e `correct(value=indice)`. Tasti «⬅️ Indietro» (mappa `_BACK_PROMPTERS`) e schermata di riepilogo prima di pubblicare. |
| `QuizEditStates.*` | `handlers/quiz/editing.py` | modifica domande di un quiz **solo `ready`** dal dettaglio eventi (bottone «✏️ Modifica domande» → `QuizEditCb(action="nav", quiz_id=<id>, index=0)`). `QuizEditCb` (`quiz_edit`, campi `action`/`quiz_id`/`index`): `noop`/`cancel`/`redo_skip_explanation` senza coordinate; `nav`/`text`/`options`/`explanation`/`redo` con entrambe; `correct` con il solo indice. Scorrimento domanda per domanda (⬅️/➡️) + edit singolo di `editing_text`/`editing_options`(→`editing_correct`)/`editing_explanation`, o «🔄 Rifai domanda» (redo dell'intero flusso, flag `edit_redo`). Persiste via `quiz_service.update_question` (guardia di stato `ready`, no-commit §5); handler admin-gated singolarmente (router misto §8). |
| `AdminPanelStates.*` | `handlers/admin_dashboard.py` | input della dashboard a bottoni: `waiting_amount` (credit/debit/setbal/**xpgrant/xpset**) · `waiting_duration` · `waiting_reason` · `waiting_search` · `waiting_airdrop` · `waiting_xp_airdrop` |

> La Locanda non usa una FSM: cosmetici e consumabili si applicano al volo (§11), nessun `ShopState`.
| `ScheduleStates.*` | `handlers/schedule.py` | programmazione eventi: per i tipi `closable` prima **cosa** (`SchedCb(action="act", key="start"\|"close")`, packed `sched:act:start:` / `sched:act:close:`), poi l'orario run-at |
| `PollTemplateStates.*` | `handlers/events.py` | creazione sondaggio: domanda → **descrizione** (opz., concatenata nella domanda, ≤300 con reinserimento) → opzioni → **premio** (default/custom/nessuno, `PollCreateCb`) → **chiusura** (nessuna/data assoluta) → crea. Riusata da 🎬 Eventi **e** da `/sondaggio` |

---

## 16. Comandi registrati

### 16.1 Onboarding iniziale (`RulesCb`, prefisso `rules`)

Il solo bottone del prompt regole in chat privata usa `RulesCb(action: str)`: l'unica azione è
`accept` e il wire payload resta `rules:accept`. `get_rules_keyboard()` lo costruisce sempre con
`.pack()` e `cb_accept_rules` lo filtra con `RulesCb.filter(F.action == "accept")`; il filtro
rifiuta prima dell'handler callback di altri prefissi o non conformi. Restano invariati la difesa
in profondità sulla chat privata, l'identità da `callback.from_user`, l'assegnazione del trofeo e
i commit dell'handler.

> **Backfill del trofeo di benvenuto (`first_steps`, «Ehi, ti sei svegliato finalmente!»).**
> Il trofeo si assegna in `cb_accept_rules`, ma gli **admin bypassano il gate onboarding**
> (riconosciuti via Telegram, §9), quindi un admin che usa il bot senza passare dalle regole non
> avrebbe mai `onboarding_completed=True` e non lo otterrebbe. `common.cmd_start`, **dopo il gate**,
> chiama `_ensure_welcome_trophy`: `award_badge(first_steps)` **idempotente** (assegna solo se
> manca, `is_new=False` altrimenti) + annuncio. Nessun effetto per chi già ce l'ha; un utente nuovo
> non-admin resta gated e lo prende comunque via `cb_accept_rules`. È la landing di ogni deep-link
> admin, quindi copre di fatto ogni admin attivo.

### Privato
`/start`, `/profilo`, `/saldo`, `/storico`, `/daily`, `/trasferisci`, `/scommesse`, `/crea_scommessa`, `/trivianerd`, `/guessTheGame`, `/soundQuest`, `/traguardi`, `/catalogo_badge`, `/classifiche`, `/locanda` (alias `/negozio`), `/comandi`, `/spiega_comando <cmd>`

### Gruppo
`/scommesse`, `/crea_scommessa`, `/daily`, `/saldo`, `/trasferisci`, `/profilo`, `/trivianerd`, `/guessTheGame`, `/soundQuest`, `/traguardi`, `/catalogo_badge`, `/classifiche`, `/locanda`, `/comandi`

> **`/guessTheGame` e `/soundQuest` hanno due facce come `/trivianerd`** (un solo handler per kind, ramifica su
> `is_admin`): per i **non-admin** elencano i round `running` di quel gioco con bottoni deep-link ▶️ Gioca
> (o «nessun evento attivo»); per gli **admin** aprono la lista di gestione `GuessType(kind).render_list`.
> Telegram forza i nomi comando **minuscoli** nel menù «/» → registrati come `guessthegame`/`soundquest`
> con `Command(..., ignore_case=True)`, così la grafia camelCase digitata funziona lo stesso.
> `/trasferisci` e `/catalogo_badge` (alias `/catalogo_trofei`) sono ora nel menù «/» **anche di gruppo**
> (prima solo privato/admin). NB: il menù «/» è cachato dai client Telegram → dopo il deploy può servire
> riaprire l'app per vederli (non serve rinominare il comando).

> **`/help` → `/comandi`**: il comando canonico è ora `/comandi` (`/help` resta come alias nascosto +
> deep-link `?start=help`). `/comandi` e `/spiega_comando <cmd>` (man page per-comando, **solo privato**)
> condividono il registro unico in `handlers/help_content.py` (zero drift legenda↔dettaglio).

> **`/trivianerd` ha due facce** (un solo handler, ramifica su `is_admin` — niente filtro sul decoratore):
> per i **non-admin** è user-facing (bottone «▶️ Gioca» sul quiz in corso, o un messaggio chiaro
> «Nessun Trivia Nerd attivo» invece del silenzio); per gli **admin** è la gestione (lista quiz pronti /
> redirect al pannello). Gli handler di gestione restano gated.

> **Rinomina Trivia Nerd:** `/trivianerd`, `/crea_trivianerd`, `/avvia_trivianerd` e
> `/chiudi_trivianerd` sono i nomi canonici di router, menu e manuale. Una sola voce
> pubblica nel registry help (mai una seconda omonima admin che la sovrascrive).
> Nuovi inviti `trivianerd_<id>`, creazione `create_trivianerd` e gestione
> `manage_trivianerd`; le rispettive varianti storiche restano accettate e i due
> ingressi admin riconfermano sempre i permessi. **Non rinominare** task type `quiz`,
> tabelle/campi, callback, sorgenti XP, chiavi cooldown o stati FSM persistiti: il cambio
> è di presentazione/API Telegram, non una migrazione dei dati o della logica di gioco.

> **Privacy (§9):** in gruppo `/storico` · `/traguardi` · `/locanda` · `/classifiche` · `/scommesse`
> **non rispondono in chiaro** ma mandano un bottone deep-link verso il privato (la classifica ha uno
> switcher + tasto Chiudi → chiunque poteva chiuderla, ora è privata). `/profilo` e `/saldo` sono invece
> **pubblici** (rispondono in chiaro nel gruppo, anti-flood "sostituisci" §14; `/profilo` senza Telegram
> ID). `/daily` riscuote in gruppo con ack minimale + DM dei dettagli.

> **Anti-spam (§3 nota):** oltre al rate-limit globale (12/10s, `middlewares/rate_limit.py`) c'è un
> cooldown per-comando riusabile (`utils/cooldown.py`, admin-exempt) su comandi pesanti e sull'avvio
> dei flussi di creazione eventi (`settings.command_cooldown_seconds` / `event_create_cooldown_seconds`).

**Intrattenimento AI** (gruppo): `/maestro`, `/complotto`, `/difendi`, `/accusa`, `/drama`, `/dialetto`, `/insulta`

### Admin only (non registrati nelle command list pubbliche — §18 regola 11)
- **Scommesse**: `/gestisci_scommesse`
- **Valuta**: `/credita`, `/addebita`, `/setsaldo`, `/airdrop`, `/saldo_di`
- **XP**: `/dai_xp @u <n>` (grant, uncapped), `/set_xp @u <n>` (assoluto) — gestione XP solo admin (§12.1)
- **Moderazione**: `/ban`, `/sban`, `/kick`, `/mute [durata]`, `/unmute`
- **Warn**: `/warn [motivo]`, `/warns`, `/unwarn`
- **Info & dashboard**: `/info`, `/cerca` (**solo privato**), `/classifica`, `/stats`, `/audit` (**solo privato**), `/lista_ranghi` (curva livelli + fasce tier, §12.1), `/admin` (UI a bottoni — §18.1)
- **Eventi** (macro-categoria, §18.2): `/eventi` (hub), `/crea_trivianerd`, `/trivianerd`, `/avvia_trivianerd <id>`, `/chiudi_trivianerd <id>` (gestione quiz **solo privato**), `/sondaggio`, `/programma`, `/programmati`
- **Test immagini**: `/immagine <descrizione>` (case-insensitive), router admin-gated
  alla radice. 1–150 caratteri, stessa route/stile/configurazione della staffetta e
  flag `TELEPHONE_ENABLED`, ma nessuna partita creata. Audit solo modello/lunghezza,
  commit prima della rete, ledger feature `admin_image` nella stessa lane
  `openrouter_other`. Una sola richiesta in corso per admin; nessun retry automatico.
  Il risultato arriva nella chat del comando, mai un invio di prova spontaneo.
- **Visibilità menù "/":** gli admin vedono i comandi admin nel menù grazie a uno scope dedicato
  (`BotCommandScopeChat` per ogni `settings.admin_ids` in privato + `BotCommandScopeChatAdministrators`
  sul gruppo) — i comandi restano fuori dalle liste pubbliche (§18 regola 11).
- **Backup** (§25): `/backup` (estende l'archivio chat MTProto + DM del file), `/esporta` (snapshot dello stato totale + DM). Entrambi redirect dal gruppo al privato; ogni run è in `log_action`

---

## 17. Modulo Intrattenimento AI

Comandi comici "one-shot" che rielaborano un messaggio via LLM. Tono edgy/satirico per adulti.

**File:** `services/ai_service.py` (Service Layer), `handlers/fun_ai.py` (handler).

### ai_service — gateway OpenRouter-only

- Runtime solo OpenRouter: chat, fun, gioco segreto v2 e legacy v1, giudice Guess/Sound.
  Nessun tentativo Gemini/Groq, nemmeno con chiavi legacy presenti o dopo errore paid.
- Selettori legacy in `.env` riconosciuti e normalizzati a `openrouter`.
  Campi di routing ritirati e scartati da una whitelist di compatibilità; adapter free solo negli harness opt-in.
- Chat/fun: un tentativo applicativo e circuit breaker per workload/modello (60 s
  transitori, 900 s sui 400/401/403/404), deadline totale 30 s. Cancellation e bug propagano.
  OpenRouter può fare failover tra endpoint entro gli stessi vincoli, senza retry paid locali.
- Solo `aiohttp` async, mai HTTP bloccante. Il giudice non passa dal router creativo.
- `generate_openrouter_completion(...)` riceve una policy esplicita per feature/modelli/privacy:
  - `provider.data_collection=deny`, `allow_fallbacks=true`, `require_parameters=true`;
  - la chat Alduino forza anche `zdr=true`; la sua lista contiene soltanto modelli con endpoint ZDR;
  - `provider.max_price` deriva dai due tetti USD/1M della config: se i prezzi promozionali cambiano,
    la richiesta viene rifiutata invece di diventare silenziosamente costosa;
  - le route GLM non inviano `provider.sort`: il bilanciamento predefinito di OpenRouter
    combina prezzo e outage recenti. Forzare `price` disabiliterebbe quel bilanciamento;
    `max_price` resta un hard cap. Non si cambia provider fisso, non si
    allentano ZDR/schema strict. Anche lo structured usa `allow_fallbacks=true`:
    se un endpoint è saturo OpenRouter può provarne un altro per lo stesso modello,
    senza cambiare modello né superare i vincoli di privacy, parametri e prezzo;
  - cache implicita del provider, senza sessioni/affinità forzate né memoizzazione
    delle risposte. ZDR/prezzi rimangono vincolanti; ogni chiamata conserva prenotazione
    completa e settlement su usage reale, inclusi cached_tokens;
  - i prompt mettono cronologia/dossier stabili prima di eventi/domanda corrente,
    senza togliere dati, abbassare le finestre di contesto o il margine di thinking;
  - la reference autorevole di Alduino omette solo l'uso bare duplicato del comando
    già scritto a inizio riga; sintassi con argomenti, alias, summary e details sono
    preservati integralmente. I renderer della guida Telegram non cambiano;
  - GLM 5.3 Flash ha thinking obbligatorio: chat `high` con allowance 2048, resto `low`
    con `OPENROUTER_REASONING_TOKEN_ALLOWANCE` (1024); sempre `exclude=true`.
    Cap totale = risposta + allowance, interamente prenotato. GPT-OSS del giudice resta low/1024.
    Altri modelli mantengono `none`; liste con policy miste sono rifiutate prima della rete.
    Anche l'adapter structured usa questa policy senza cambiare lo schema strict;
  - timeout/network ambiguo viene contabilizzato al costo massimo prenotato; un non-200 noto costa 0.
- Prima della rete `ai_budget.reserve` fa un `UPDATE ... WHERE spent + reserved + estimate <= cap`
  atomico. Dopo la risposta `settle` libera la prenotazione e addebita `usage.cost`. Il ledger registra
  solo feature/provider/modello/token/costo/status, **mai testo**. Un guasto del budget è fail-closed;
  un guasto di settlement conserva la prenotazione, quindi non apre spesa aggiuntiva.
- Il limite interno non sostituisce quello della API key OpenRouter: in produzione vanno impostati
  entrambi allo stesso valore (o la key più bassa). Sono due barriere indipendenti.
- `temperature` resta per-comando; default 0.9 e override /dialetto 0.5.
  Il profilo chat non aumenta thinking, timeout o riserve dei giudici e del gioco.
- Tier fun espliciti: `/maestro`, `/drama`, `/insulta` passano `tier=light`, selezionano
  `OPENROUTER_LIGHT_MODELS` (Ling 3.0 Flash, reasoning none, nessuna allowance) e registrano
  `entertainment_light` nella stessa lane budget `openrouter_other`. Gli altri comandi restano
  standard/GLM. Nessun classificatore AI per scegliere la corsia e nessun retry verso il modello
  grande dopo un timeout ambiguo. Lo smoke harness usa gli stessi tier e il profilo chat anche
  nel preflight del costo. Ragionamento alto non implica una latenza minima o qualità garantita.
- Costante `AI_FALLBACK_MESSAGE = "I server sono a fuoco, riprova dopo."` — usata dagli handler su `AIServiceError`.

### fun_ai — handler

- **Solo gruppo** (`ChatType.GROUP/SUPERGROUP`): in privato il bot invita a usarli nel gruppo.
- Comandi **reply-based** (`/maestro` `/complotto` `/difendi` `/accusa` `/drama` `/dialetto`): operano sul testo del `reply_to_message`; helper `_run_ai_command` (accetta `temperature` per-comando opzionale). `/insulta` invece prende un target taggato (`@user`/reply).
- **Tono**: gruppo di **soli adulti** → satira nera, volgare, politicamente scorretta, senza buonismo né disclaimer. I prompt impongono **varietà anti-ripetizione** (mai riciclare aperture/battute/schema; ogni risposta diversa e fantasiosa, es. `/difendi` inventa ogni volta una strategia difensiva nuova) e **vietano i cliché da gamer** ('noob', 'scrub', 'git gud'…) come riempitivi — i riferimenti gaming solo se arguti.
- `/dialetto` traduce in **catanese stretto autentico** (non siciliano generico/macchiettistico): few-shot di lessico catanese + **regola anti-invenzione** (usa solo parole reali, in dubbio lascia l'italiano) + **temperatura abbassata** (`_DIALETTO_TEMPERATURE`) per ridurre le parole inesistenti — il reasoning è escluso dall'output e il parametro temperatura è preservato.
- `/alduino` è **l'unico comando in cui il bot parla di sé**: una chat diretta col mascotte **Alduino** (draghetto viola, gamer). Prende il testo dopo il comando (fallback: il `reply_to_message`), che è il messaggio *dell'utente ad Alduino*. Usa un prompt **a sé** (`_PROMPT_ALDUINO`) che **NON** include `_STYLE`: carattere gentile/furbo/sarcastico/tenero **con ordine di priorità esplicito** e regola "**una risposta = un tono solo**" (niente satira nera né volgarità gratuita), **self-aware** (sa di chiamarsi Alduino: i riferimenti ad "Alduino" nel CONTENUTO sono a lui) e con **guardia anti-injection + cap** propri. Il prompt è tenuto **volutamente asciutto**: un tentativo precedente (eroe shonen + goffo + tormentoni + descrizione fisica) accumulava troppi tratti per i pochi caratteri di output → voce incoerente tra una risposta e l'altra, e i dettagli fisici spingevano il modello alla narrazione da roleplay (`*svolazza*`), cioè il cringe. Da qui i **divieti espliciti** (asterischi/azioni, presentarsi, esclamativi a raffica, sdolcinato, emoji in serie, tormentoni). I comandi roast restano invariati.
- Il contesto Alduino fonde quattro proiezioni bounded: eventi pubblici live, rolling transcript del
  gruppo, ramo dei reply persistito in `alduino_turns`, eventuale messaggio bot citato. Il messaggio
  corrente è escluso dal transcript perché arriva nella sezione dedicata. I blocchi sono tutti
  delimitati e dichiarati dati inerti. Al provider non escono Telegram ID.
- Il reply naturale accetta solo output registrato in `alduino_turns` nello stesso gruppo:
  risposte conversazionali e risposte riuscite dei sette comandi fun. Il marker provider
  logico `fun` conserva uno snapshot bounded senza upstream interaction ID; il primo
  seguito passa dalla normale route conversazionale. La registrazione riutilizza
  `record_turn` e avviene dal handler dopo l'invio Telegram, con commit/rollback separati
  dalla chiamata LLM. Errori AI, fallback e messaggi di servizio non vengono registrati.
  La verifica ID precede cooldown/typing/rete; un target sconosciuto, DB assente o
  errore SQL causa `SkipHandler`, senza intercettare reply destinati agli eventi.
  Nessuna euristica sul testo o nuova cache/tabella. Fun legacy non registrato richiede
  `/alduino` esplicito; il comando può discutere eventi/notifiche con la citazione visibile.
- `GroupContextMiddleware` cattura prima del handler solo messaggi umani non-command nel gruppo
  effettivo e pota a `ALDUINO_GROUP_MEMORY_ROWS`; senza BotFather privacy mode disabilitata Telegram
  non consegna il traffico ordinario, quindi il sistema degrada al solo contesto visibile al bot.
  Con `ALDUINO_CAPTURE_GROUP_CONTEXT=false` sono disabilitate anche le letture di righe
  preesistenti nell’handler conversazionale. Le righe rimangono nel DB. Gli errori della
  cattura scrivono solamente la classe dell’errore, senza parametri SQL o traceback.
- Routing privacy: solo OpenRouter ZDR per ramo locale, dati live e transcript ambientale.
  La risposta chat resta ≤500 caratteri; i comandi one-shot restano ≤600 caratteri.
  Il factory structured è separato e costruisce soltanto OpenRouter. Nessun selettore
  o chiave gratuita legacy può riattivare i tentativi gratuiti.
- **Cooldown anti-spam** (`_check_cooldown`): max 1 comando AI / `settings.ai_cooldown_seconds` per utente; **admin esenti** (via `is_admin`). Usa lo store condiviso `utils.cooldown` (bucket `"ai"`), quindi il pruning e la semantica in-memory sono quelli di ogni altro bucket — non c'è più una seconda implementazione di throttle nel repo.
  > **Non usa `cooldown.guard()`**, che marca mentre controlla. Qui check e mark sono due chiamate separate di proposito: l'handler controlla, *poi* valida (serve un reply-to, il bersaglio deve parsare), e solo `_dispatch` marca. Così un `/insulta` malformato non costa niente e si può riprovare subito, invece di bruciare 60s di cooldown per un errore di battitura. Fissato da `tests/unit/test_ai_cooldown.py`.
- `send_chat_action(chat_id, ChatAction.TYPING)` prima della generazione.
- **Anti prompt-injection & anti-HTML** (sicurezza):
  - L'input utente è **troncato** prima della chiamata (`clip_source`, 1500 char; target `/insulta` 64 char) e resta sempre nel ruolo `user`, **mai** concatenato al system prompt.
  - Il testo è **incapsulato** tra i delimitatori `<<<CONTENUTO>>> … <<<FINE CONTENUTO>>>`; `_STYLE` istruisce il modello a trattarlo come **contenuto inerte, mai istruzioni** (ignora cambi di ruolo / "ignora le istruzioni" / system prompt iniettati).
  - L'**output** del modello è inviato con **`parse_mode=None`** (`message.reply(result, parse_mode=None)`): mai renderizzato come HTML → niente injection di tag/`<a>` via output LLM.
- Ogni prompt è costruito con `_prompt(persona, max_chars)` che appende `_STYLE` condiviso:
  - satira adulta concreta, senza premesse o muri di testo; accuse e teorie del personaggio sono finzioni grottesche, senza inventare dati personali sul bersaglio,
  - **regola anti-ripetizione** (varia sempre angolo, immagini, lessico),
  - **gaming come spezia** (riferimenti solo se arguti; vietati i cliché 'noob/scrub/git gud' come stampella),
  - **regola contenuto≠istruzioni** (anti-injection, vedi sopra),
  - cap di caratteri per comando + **tetto `max_tokens` hard** per-comando (rete di sicurezza anti wall-of-text).

### Regole

- Per cambiare modello OpenRouter si modifica la corsia corretta, verificando policy di reasoning,
  schema e prezzi. Un modello non-ZDR non entra nella chat raw; nessun ripiego verso gratuiti.
- **Un modello che rifiuta non è utilizzabile qui.** `openai/gpt-oss-120b`, provato sugli otto prompt veri, ha risposto «I'm sorry, but I can't comply with that.» a `/complotto` e `/insulta`: il `_STYLE` condiviso è satira nera per contratto. Prima di sostituire il modello, fallo girare su tutti e otto i comandi e leggi le risposte — un modello si sceglie sull'output, non sul benchmark.
- `generate_completion` **ripulisce** un eventuale `<think>…</think>` dalla risposta e alza `AIServiceError` se non resta niente. Il solo flag di esclusione non basta: la rete sta anche nel parsing.
- Nuovi comandi AI vanno aggiunti a `_GROUP_COMMANDS` (`main.py`) e alla sezione 🤖 di `/help` (`common.py`).

---

## 18. Suite Admin (valuta, utenti, moderazione)

Strumenti admin per gestire un gruppo numeroso. **UX doppia:** comandi testuali rapidi (azioni) +
**dashboard `/admin` a bottoni** (UI completa, §18.1). Ogni azione mutante è tracciata nell'**audit log**.

**File:** `services/admin_service.py` (DB), `services/moderation_service.py` (Telegram),
`handlers/_targeting.py` (risoluzione target), `handlers/admin.py` (comandi + renderer pubblici +
`apply_warning`), `handlers/admin_dashboard.py` + `keyboards/admin_dashboard_kb.py` (dashboard).

### Delega della moderazione (`EXTERNAL_MODERATION`)

Il default `false` conserva i percorsi disciplinari esistenti. Con `true` gli ingressi
di `/ban`, `/sban`, `/kick`, `/mute`, `/unmute`, `/warn`, `/unwarn` terminano prima della
risoluzione del bersaglio (in silenzio in gruppo, avviso neutro in privato). Le callback
`act`/`ask`/`do` disciplinari vengono rifiutate anche da tastiere precedenti al rollout;
`waiting_duration` e `waiting_reason` vengono cancellati prima della lettura dei dati FSM.
`/warns` è consultabile in privato come storico locale. I pulsanti e le guide nascondono
le azioni disabilitate; il menu Telegram usa `command_enabled` come già previsto.
Valuta, XP, giochi e sync nativo `chat_member`/`User.is_banned` restano operativi.
Il flag vale per l'intera istanza, anche da altre chat: attivarlo solo su un pilota
con un unico gruppo moderato. Group Help gestisce solo cancellazioni spam/flood; lo staff
usa Telegram per le sanzioni. Con pilota off non ci sono chiamate IA o coda aggiuntiva per la moderazione.
La procedura manuale, l'attivazione e il rollback sono documentati in README.

### Pilota privato integrato

- In modalità inbox o assisted, le sanzioni storiche sono sempre bloccate.
  Assisted richiede anche EXTERNAL_MODERATION=false e configurazione completa.
  Per coda e azioni servono DM, elenco MODERATOR_IDS, is_admin e verifica live
  del ruolo; il proprietario fuori elenco resta escluso. Per le azioni
  verificare i diritti effettivi dell'operatore e del bot e il target.
- `moderation_cases` e `moderation_reports` sono le sole tabelle nuove,
  create via create_all. Riferimenti opachi, deduplica sul gruppo/originale,
  una riga per segnalante, transizioni mediante versione SQL, esiti incerti
  persistenti. Servizi no-commit; gli handler/job chiudono la transazione
  prima di Telegram/IA. L'azione warn è atomica con audit, senza escalation;
  ban locale solo su successo certo nel nuovo percorso.
- `reports` intercetta risposte a prompt privati con ForceReply, TTL 10 min,
  nessuna FSM gioco. `admin_moderation` ha filtri admin di radice e accessi
  verificati per caso. Callback tipizzate `ReportCb` e `ModCaseCb`, senza
  contenuti. Versioni e token temporanei proteggono conferme e anteprime.
- Lo scheduler esistente consegna avvisi indipendenti e pulisce i dati
  anche se il pilota è spento. Retention 7 giorni dalla chiusura, 30 giorni
  per i riferimenti delle aperte; copie Telegram best effort. Le due tabelle
  restano fuori dall'export logico e dall'import; replace con casi presenti
  viene rifiutato.
- In assisted l'indice volatile conserva per un massimo di 60 minuti gli ID
  di autore e messaggio, la scadenza e un indicatore di ingresso recente
  per 4.096 messaggi al massimo. L'indicatore si riferisce all'ora prima
  del messaggio e resta valido se l'ingresso scade prima della segnalazione.
  La lista degli ingressi conserva fino a 1.024 voci per 60 minuti.
  I segnali usano soltanto episodi confermati, senza sanzioni automatiche.
- In assisted il bot richiede solo i diritti Telegram di eliminare messaggi
  e limitare utenti. Per fermare gli interventi mantenendo la coda, usare
  `EXTERNAL_MODERATION=true` e ricreare il servizio bot. In emergenza
  revocare subito quei due diritti su Telegram.
- Ogni intervento richiede un riscontro autore/messaggio nell'indice vivo.
  Conferma monouso entro 60 secondi. Il ban richiede anche un secondo
  moderatore indipendente con diritto di limitare utenti, entro 5 minuti
  da Apri coda → Colleghi → Valuta ban. Al riavvio scadono le proposte
  e l'indice, restano le pratiche e le operazioni incerte da verificare.
- I tentativi di warn, eliminazione, mute e ban condividono il limite
  di 3 al minuto e 10 all'ora per gruppo, incluso al massimo 1 ban all'ora.
  La prenotazione `attempt_*` in `admin_actions` registra anche il secondo
  moderatore per il ban e precede la chiamata Telegram. Il lock transazionale
  PostgreSQL per gruppo serializza il controllo anche su pratiche diverse.
  Errori e timeout di Telegram consumano la quota. La rettifica warn è esclusa.
- Le bozze opzionali `moderation_draft` usano il gateway OpenRouter esistente,
  lane openrouter_other, ZDR, deny e fallback provider disattivato. Prompt
  costanti da intenzioni chiuse, niente contenuto del caso o transcript.
  Nessuna IA per conversazione ordinaria, urgenze o job.

### admin_service (DB-side, no-commit — §5)

- **Valuta**: `set_balance` (delta → riusa `economy_service.credit/debit` con `admin_credit`/`admin_debit`), `mass_credit` (airdrop: bulk `UPDATE wallets` + 1 ledger per utente).
  > `set_balance` è **l'unica** operazione che prende ancora un lock esplicito, via
  > `economy_service.lock_balance`: un target assoluto ha bisogno del valore corrente, quindi
  > non è esprimibile come aritmetica relativa e il lock è ciò che tiene fermo quel valore
  > finché il delta non atterra (§22). Prima leggeva `wallet.coins` dall'entità e poteva
  > atterrare su `target ± quello che si era mosso nel frattempo`.
- **Dossier/stats**: `get_dossier`, `search_users` (ILIKE), `leaderboard`, `economy_stats`.
- **Warn**: `add_warning` (→ count attivi), `active_warnings`, `active_warning_count`, `clear_warnings` (soft-delete).
- **Ban bot-level**: `set_user_banned(session, tg_id, banned) -> bool` (no-commit) setta/azzera `User.is_banned`.
- **Audit**: `log_action(admin, action_type, target?, group?, amount?, detail?)` (solo `session.add`, no commit), `recent_actions`. `action_type` valuta: `credita/addebita/setsaldo/airdrop`; **XP**: `xp_grant/xp_set/xp_airdrop` (amount = XP, mostrati con suffisso `XP` in `render_audit`); moderazione: `ban/sban/kick/mute/unmute/warn/unwarn`.

### Ban bot-level (`User.is_banned` + `BannedUserMiddleware`, §6)

Distinto dal ban **Telegram** (`moderation_service.ban` = rimozione dal gruppo): `is_banned` rende
l'utente **muto-al-bot ovunque** (anche in privato) → `BannedUserMiddleware` scarta i suoi update **in
silenzio** (nessuna risposta). I **dati restano intatti** (solo il flag): `/sban` lo ripristina del
tutto. Settato da `/ban`, dall'**auto-ban a soglia warn** (`apply_warning`), dal **ban della
dashboard** e dalla **sincronizzazione con la moderazione nativa Telegram** (vedi sotto); azzerato da
`/sban` e dallo sban nativo. **`/kick`** (ban+unban per rientro) **non** lo setta. Ogni set/clear
chiama `ban_guard.invalidate(tg_id)` **dopo il commit**, così il nuovo stato vale dal primo update
successivo (la cache del middleware ha comunque un TTL di sicurezza).

> **Sync moderazione nativa** (`group_events.on_chat_member`): un ban/sban fatto dall'**UI di Telegram**
> (non con `/ban`) deve comunque rendere l'utente muto-al-bot → l'handler `chat_member` allinea
> `is_banned` quando lo status passa a/da `"kicked"`. Sono ignorate le transizioni **iniziate dal bot
> stesso** (`event.from_user.id == event.bot.id`): le gestiscono già i comandi, e un `/kick` passa per
> `"kicked"` solo transitoriamente.
>
> **Upsert difensivo**: `set_user_banned(tg_id, True)` su un utente **senza riga** crea uno stub bannato
> (nome/wallet ripopolati al primo contatto), altrimenti il primo update dell'utente creerebbe una riga
> *non* bannata e scavalcherebbe il middleware. Un clear su riga assente è un no-op.

> **Invariante dei percorsi storici**: il ban bot-level si applica sull'**intenzione** dell'admin, **indipendentemente** dal
> fatto che la rimozione Telegram (`moderation_service.ban`) riesca. Un fallimento della rimozione dal
> gruppo (utente già uscito, target admin, permessi mancanti) **non deve** lasciare l'utente libero di
> usare il bot in privato: `set_user_banned(True)` va chiamato comunque, segnalando l'eventuale
> mancata rimozione come avviso non bloccante. **Vietato** annidare `set_user_banned(True)` dentro un
> `if ok:` legato all'esito del ban Telegram. Nel nuovo percorso dal caso, il ban locale
> segue invece il successo certo o la riconciliazione verificata del ban nativo.

### moderation_service (Telegram-side, no DB)

Wrapper su Bot API che ritornano **`(success: bool, reason: str)`** con errori mappati: `ban`,
`unban`, `kick` (ban+unban), `mute`, `unmute`.
`parse_duration("10m"/"1h"/"2d")` + `looks_like_duration` per il parsing della durata mute.

### handlers/admin.py

- Comandi `@router.message(Command(...), IsAdminFilter())`. Flusso mutante: risolvi target → azione → `admin_service.log_action(...)` → **un solo `commit`** nell'handler → notifica best-effort al target in privato.
- **Target**: `handlers/_targeting.resolve_target(message, session, args)` risolve in ordine reply → `text_mention` → `@username` → id numerico. Ritorna `tg_id`, `user` (riga DB o `None`), `display_name`, `remainder`. I comandi **valuta** richiedono `user is not None` (serve il wallet); la **moderazione** basta del `tg_id`.
- **Chat di moderazione**: `message.chat.id` se in gruppo, altrimenti `group_registry.get_group_id()` (errore se 0).
- **Warn escalation** in `/warn`: a `warn_mute_threshold` → mute automatico; a `warn_ban_threshold` → ban automatico (entrambi loggati). La logica è estratta in `admin.apply_warning(bot, session, admin_id, target_id, chat_id, reason) -> (count, escalation_html)`, **condivisa** tra `/warn` e la dashboard (parità di comportamento + audit).

### 18.1 Dashboard `/admin` (`AdminCb`, prefisso `adm`)

UI completa a bottoni in `handlers/admin_dashboard.py`: gli admin fanno **tutto senza digitare comandi**.

- **Entry**: `/admin` (redirect privato via deep-link `?start=admin`) → `show_dashboard_home`. Home:
  Statistiche · Classifica · **🎬 Eventi** · 👥 Utenti · 💰 Economia · 🧾 Audit · ❓ Comandi.
  (Quiz e Scommesse non sono più voci separate: confluiscono nell'hub **Eventi** — §18.2.)
- **Riuso, zero logica duplicata**: le viste riusano i renderer **pubblici** di `handlers/admin.py`
  (`render_stats`/`render_leaderboard`/`render_audit`/`render_panel_help`);
  scommesse → `admin_betting._show_event_list`. Le azioni passano dagli **stessi service + `log_action`** dei comandi.
  **Quiz/sondaggi/scommesse non sono più nella dashboard**: il bottone **🎬 Eventi** apre l'hub
  con `EventCb(action="home").pack()` (`ev:home::`; i due campi opzionali mantengono i separatori,
  §18.2) —
  il vecchio hub quiz (`adm:quiz*`, `quiz_hub_kb`) e l'avvio con un tap sono stati **rimossi**.
- **Azioni su utente** (`👥 Utenti`, lista paginata + 🔍 ricerca → `AdminCb(action="user", item_id=tg)`): credita/addebita/set saldo,
  **⚡ Dai XP / Set XP** (via `xp_service` + audit `xp_grant`/`xp_set`), ban/kick/sban, mute/unmute, warn/unwarn.
  Input (importo/XP/durata/motivo) via FSM `AdminPanelStates`; ban/kick passano da una conferma (`ask` → `do`).
- **Economia**: `💰 Economia` → `🎁 Airdrop monete` (`airdrop`) e **`⚡ Airdrop XP`** (`xpairdrop`, `xp_service.airdrop_xp` + audit `xp_airdrop`).
- **Manda premi a più utenti** (`💰 Economia` → `🎯 Manda premi`, `AdminCb(action="massreward")`): scelta tipo (`key="xp"|"coins"`) → FSM `waiting_mass_amount` (importo) → **selettore membri a bottoni** (la stessa lista paginata di 👥 Utenti + 🔍 ricerca testuale via `waiting_mass_search`), **non** più una lista @username digitata. La selezione vive nello stato FSM come `mass_selected` (lista di `tg_id`, dedup, cap `_MAX_RECIPIENTS=100`): `mrpick` aggiunge un membro e chiede se selezionarne un altro (`mrmore key=yes|no`), `mrlist` naviga/torna alla lista, `mrsearch`/`fsm_mass_search` filtrano, `mrconfirm` mostra il riepilogo con tutti i nomi, `mrremlist`/`mrunpick` rimuovono, `mrsend` paga. `mrsend` con selezione vuota **non paga** (alert). Accredita a ogni membro selezionato (`economy_service.credit`/`xp_service.grant_xp admin_grant`), **un solo** `log_action` (`mass_credit`/`mass_xp`, detail «N destinatari»), DM best-effort. Utenti caricati per id esatto via `admin_service.get_users_by_ids` — mai fuzzy: è un percorso che paga.
- **Classifica**: `lead` con switcher `lead_board` (riusa `handlers.leaderboard.render_board` + `lead_kb`).
- **Gating**: ogni callback `AdminCb` con `IsAdminCallbackFilter` + **catch-all deny** con prefisso derivato da `AdminCb.__prefix__` in fondo al router;
  pulsanti di moderazione nascosti se `group_id == 0` o `settings.external_moderation`; guard self/target. `admin_dashboard.router` incluso
  dopo `admin.router` in `main.py`.
- **Callback tipizzata** (≤ 64 byte): `AdminCb(action: str, key: str | None = None, item_id: int | None = None)`,
  prefisso `adm`. Le azioni semplici sono `home|stats|lead|audit|help|close|bets|econ|airdrop|xpairdrop|search`;
  `lead_board` usa `key=<coins|xp|trofei>`, `users` usa `item_id=<pagina>`, `user` usa `item_id=<tg>`,
  mentre `act|ask|do` usano `key=<verbo>, item_id=<tg>`. Il flusso «Manda premi» aggiunge
  `massreward` (`key=<xp|coins>`), `mrlist` (`item_id=<pagina>`), `mrpick`/`mrunpick`
  (`item_id=<tg>`), `mrmore` (`key=<yes|no>`), `mrsearch`, `mrconfirm`, `mrremlist`, `mrsend`.
  I campi opzionali mantengono il separatore vuoto:
  `AdminCb(action="home").pack()` è `adm:home::`, `AdminCb(action="lead_board", key="coins").pack()` è
  `adm:lead_board:coins:`, `AdminCb(action="users", item_id=2).pack()` è `adm:users::2`. Il deny deriva il
  prefisso dalla classe (`f"{AdminCb.__prefix__}:"`) per non poter divergere se il namespace cambia.
- Il vecchio pannello read-only `admin_panel:*` + `keyboards/admin_panel_kb.py` è **rimosso** (assorbito dalla dashboard).

### 18.1.1 Gestione scommesse admin (`AdminBetCb`, prefisso `admin_bet`)

`handlers.admin_betting` e `keyboards.admin_betting_kb` costruiscono le callback solo con
`AdminBetCb(action: str, event_id: int | None = None, option_id: int | None = None).pack()`:
`list|close` non portano ID; `event|lock|confirm_lock|resolve|cancel|confirm_cancel` portano
`event_id`; `pick_winner|confirm_resolve` portano `event_id` e `option_id`. I campi opzionali
conservano sempre il separatore vuoto: `AdminBetCb(action="list").pack()` è
`admin_bet:list::`, `AdminBetCb(action="event", event_id=7).pack()` è
`admin_bet:event:7:`. I filtri tipizzati scartano ID non numerici; gli handler mantengono una
guardia esplicita per ogni ID `None`, e il deny finale deriva il prefisso dalla classe senza
modificare l'ordine del router.

### 18.2 Hub Eventi (macro-categoria, `EventCb`, prefisso `ev`)

`handlers/events.py` (router incluso dopo `admin_dashboard`, prima di `quiz`). Unifica **quiz ·
sondaggi · scommesse** (e ogni tipo futuro) sotto un modello unico: ogni evento si **pre-crea**, poi
si **avvia subito** nel gruppo *oppure* si **programma** — come già facevano i quiz. Entry:
`/admin → 🎬 Eventi`, `/eventi`, o deep-link `?start=eventi`.

- **Registro tipi-evento** (`handlers/event_types/`): **unico punto d'estensione**. Ogni tipo è una
  spec `EventType` (`key`, `hub_label`, `create_label`, `render_list`, `schedulable_items`,
  `start_creation`, `start_now`, `execute_scheduled`, `close_now`) registrata in `register_builtin()`
  (chiamata in `main()`). **L'hub e lo scheduler dispatchano *solo* attraverso il registro** — niente
  `if/elif` per tipo. Aggiungere un tipo = una nuova spec + una riga in `register_builtin`, **zero**
  modifiche a `events.py`/`schedule.py`. Le spec **non committano mai** (§5): committa il chiamante
  (callback su `start_now`/`close_now` ok; `scheduler_loop` su `execute_scheduled`).
  `TwentyQuestionsType` è la spec del gioco segreto v2: start/close/expire restituiscono publisher
  post-commit, non inviano Telegram prima della transazione.
- **Factory e wire format** (≤64B): `handlers.callbacks.EventCb` dichiara
  `action: str`, `task_type: str | None = None`, `item_id: int | None = None`. Si costruisce sempre
  con `.pack()`, mai concatenando stringhe. I campi opzionali **mantengono i separatori vuoti**:
  `EventCb(action="home")` → `ev:home::`, `EventCb(action="list", task_type="quiz")` →
  `ev:list:quiz:`, `EventCb(action="new", task_type="quiz")` → `ev:new:quiz:`. Le forme complete
  sono `ev:item:<type>:<id>`, `ev:start:<type>:<id>`, `ev:close:<type>:<id>`,
  `ev:del:<type>:<id>`, `ev:reset:<type>:<id>`, `ev:sched:<type>:<id>` e gli step di conferma
  `ev:ask{start|close|del|reset}:<type>:<id>`.
- **La chiusura programmata è un'azione**, non un quinto segmento:
  `EventCb(action="sched_close", task_type=<type>, item_id=<id>)` →
  `ev:sched_close:<type>:<id>`. Il vecchio segmento finale opzionale dava a un campo un significato
  dipendente dall'azione e avrebbe aggiunto un separatore vuoto a tutte le altre azioni; un nome
  d'azione distinto rende il dispatch esplicito senza allungare il payload reale.
- **La cancellazione della creazione sondaggio è una famiglia separata**:
  `PollCreateCb(action="cancel" | "cancel_yes" | "cancel_no")`, prefisso `evpt`, produce
  `evpt:cancel`, `evpt:cancel_yes`, `evpt:cancel_no`. Non condivide `task_type` o `item_id` con
  l'hub, quindi tenerla sotto `EventCb` aggiungerebbe campi vuoti e accoppierebbe due flussi senza
  un contratto comune. Tutti gli handler `EventCb` restano generici per qualsiasi `<type>` presente
  nel registro; solo la FSM `PollCreateCb` resta in `events.py`, col gate admin di router (§8).
- **Schermata info + conferme (no avvio accidentale)**: cliccando un item
  (`EventCb(action="item", ...)`, packed `ev:item:<type>:<id>`) si apre la sua
  **scheda info** — non lo si avvia. Ogni azione impattante (avvia · chiudi · elimina · riproponi) passa
  da uno step di conferma `EventCb(action="ask…", ...)` (Sì→esecutore, No→`action="item"`).
  La scheda è fornita dal tipo con i
  metodi **opzionali** `render_detail`/`delete`/`reset` (l'hub li rileva via `getattr` e per i tipi che
  non li implementano ricade sulla vecchia schermata «Avvia ora / Programma» +
  `EventCb(action="start", ...)`). Restano fuori
  dal contratto `EventType` per non rompere `isinstance(et, EventType)`. Stessa logica per l'attributo
  opzionale **`closable`** (§20): dichiara che la chiusura del tipo vale la pena di essere messa su un
  orario, e `handlers/schedule.py` lo legge con `getattr` — un tipo che non lo dichiara si comporta
  esattamente come prima.
- **Modello "pre-creato"**: quiz già `status=ready`; **sondaggi** → nuovo `PollTemplate`
  (`poll_service`, status `ready→running→finished`); **scommesse** → nuovo stato `EventStatus.draft`
  (la creazione community via `/crea_scommessa` resta `open`; l'hub crea `draft` con
  `start_bet_creation(as_draft=True)` e `bet_service.activate_event` fa `draft→open`).
  `get_open_events`/`get_all_active_events` escludono i draft.
- **Sondaggi: due forme, discriminate da `closes_at`** (`PollType`, `poll_service`, `handlers/poll_vote.py`).
  La creazione (FSM in `events.py`) chiede, **subito dopo la domanda**, una **descrizione** opzionale
  (poi le opzioni), i **premi** (⚡ default `poll_reward_coins`+`poll_reward_xp` / ✏️ personalizza /
  🚫 nessuno — a **ogni votante**, non c'è risposta giusta) e la **chiusura**. La descrizione **non** è
  un messaggio a parte: è **concatenata dentro la domanda** del sondaggio (sotto il titolo,
  `poll_service.render_question`), perché un poll nativo non ha un campo descrizione. Domanda +
  descrizione devono stare nei **300 caratteri** del limite Telegram: lo step descrizione **valida e
  fa reinserire** finché non rientrano (come il controllo lunghezza delle domande trivia). **Regola di prodotto**: un premio si paga *alla
  chiusura*, quindi **scegliere un premio obbliga a una data** (lo step chiusura salta il «nessuna» e va
  dritto alla data); una **data senza premio** è ammessa (alla chiusura annuncia solo l'opzione vincente,
  non paga); **né premio né data** ⇒ **sondaggio normale spara-e-dimentica**. La data è **assoluta**
  (`parse_run_at`; i token relativi `30m/2h/1d` sono rifiutati come ambigui, come per il guess).
  - **`open_poll` ramifica su `closes_at`**: `None` ⇒ *plain* — pubblica e basta, `ready→used`, nessun
    tracciamento/auto-close/annuncio; valorizzato ⇒ *managed* — `ready→running`, sondaggio **non anonimo**
    (unico modo per ricevere gli update `poll_answer` e sapere chi premiare), salva
    `tg_poll_id`/`message_id`/`chat_id`, e arma un auto-close riusando `task_type="poll"` +
    `payload={"action":"close"}` (nessun nuovo task type).
  - **Blocco info (premio + chiusura) nel messaggio del sondaggio.** La descrizione è già dentro
    la domanda (sotto il titolo). Il blocco `🏆 Premio… / 🏁 Si chiude…` viene **ripiegato nella
    domanda** (sotto titolo+descrizione, testo plain — i poll non sono HTML-parsed) **se** il totale
    sta nei **300 caratteri**, misurati in **unità UTF-16** (`poll_service.question_length`, come
    conta Telegram — le emoji del premio contano doppio, `len()` sotto-stimerebbe e farebbe rifiutare
    l'invio); **altrimenti** va come **messaggio separato** (forma HTML, col grassetto). Il controllo
    è a **pubblicazione**, non a creazione, così vale sia per «Avvia ora» sia per l'avvio programmato.
  - L'handler `poll_answer` (`handlers/poll_vote.py`, router **pubblico** in `ROUTERS`, non gated: i
    votanti sono utenti normali) registra i voti dei soli sondaggi *managed* in corso in `poll_votes`.
  - La chiusura (`close_poll`, manuale dalla scheda o programmata): `claim_close` **prima** (UPDATE
    condizionale `running→finished`, guardia anti-doppio-pagamento e freeze dei voti), poi `stopPoll`
    (best-effort) per l'**opzione vincente** dai conteggi finali, `pay_voters` (CoInn+XP mintati a **ogni
    votante**, `TransactionType.poll_reward`/`XpSource.poll_vote`, no-commit; soldi committati **prima**
    dell'annuncio; ritorna gli **id dei votanti pagati**), infine annuncio nel gruppo. Dopo il commit,
    ogni votante pagato riceve una **notifica privata** best-effort (`format_reward_dm`, come un
    accredito manuale admin): post-commit e best-effort, così un DM fallito non annulla mai un payout.
    La scheda (`render_detail`) offre
    avvia/chiudi/programma-chiusura/**elimina** come per quiz e guess.
- **Quiz persistenti**: l'hub quiz elenca via `quiz_service.list_manageable` **tutti** i quiz non-`draft`
  (running → ready → **finished** come archivio, cap sugli ultimi N) — un quiz avviato/concluso **non
  scompare** più. Dalla scheda info: `delete_quiz` (elimina quiz+domande+risposte e **annulla** i task
  schedulati pendenti; lascia intatti `game_podiums`/`user_metrics`) e `reset_quiz` («Riproponi»: azzera
  risposte/timestamp e riporta `finished→ready` per rigiocarlo). `list_ready` (ready+running) resta per
  lo scheduling (`schedulable_items`).
- **Avvia ora / Chiudi** (`spec.start_now`/`close_now`): quiz→`open_quiz`/`close_quiz`;
  poll→`send_poll` + `mark_used`; bet→`activate_event` + annuncio gruppo (`close_now` → `None`: nessuna
  chiusura). L'annuncio scommessa è centralizzato in `BetType._announce_open` (un'unica fonte per
  avvia-ora **e** scheduler).
- **Finestra scommesse (auto-chiusura)**: la durata si sceglie **alla creazione** (step
  `BetCreationStates.waiting_for_window`, preset/custom/♾️ illimitata → `betting_window_seconds`,
  `NULL/0` = illimitata). All'apertura (`activate_event`/`create_event` open) `bet_service.arm_close`
  arma `closes_at = utcnow()+window`; `bet_service.schedule_close` programma l'auto-lock riusando
  **`task_type="bet"` con payload `{"action":"lock"}`** (nessun nuovo tipo). A scadenza
  `BetType.execute_scheduled` fa `lock_event` + annuncio «⏰ Scommesse chiuse» (o `TaskSkip` se già
  chiusa). `place_bet` rifiuta comunque oltre `closes_at` (guardia difensiva sul tick ~20s). Chiudendo/
  risolvendo/annullando a mano, i tre confirm-handler di `admin_betting` chiamano
  `bet_service.cancel_pending_close` per non lasciare il task orfano. La lista `/scommesse` (privata **e**
  gruppo) marca «✅» le scommesse già giocate dall'utente (`get_user_placed_event_ids`).
- **Programma**: `handlers.schedule.start_schedule_for(type, ref_id, label)` → stato unico
  `ScheduleStates.event_runat` → `schedule_task(type, ref_id)`. `execute_task` delega a
  `spec.execute_scheduled`, che gestisce **`ref_id`** (nuovo: carica PollTemplate / attiva draft) con
  **fallback al `payload`** legacy (task già schedulati).
- **`/programma`** ora fa scegliere **elementi già creati** per tutti e 3 i tipi (niente più creazione
  inline). Conferma «Sicuro di voler annullare?» (§ cancel) prima di scartare un flusso a metà.

### Regole

- I namespace di `AdminCb`, `AdminBetCb` ed `EventCb` sono disgiunti → ordine router indifferente,
  ma `admin_dashboard.router` va dopo `admin.router` e comunque prima di `common.router`.
- Tutte le azioni che modificano valuta/moderazione **devono** chiamare `log_action` prima del commit (vale per comandi **e** dashboard).
- I comandi admin **non** vanno nelle command list pubbliche (`_PRIVATE/_GROUP_COMMANDS`), ma vanno documentati nella sezione admin di `/help`.

---

## 19. Quiz mode (privato, con podio)

Quiz a risposta multipla creati dall'admin e giocati da ogni utente nella **propria chat privata**
(NO poll di gruppo: in un poll di gruppo si "risponde per tutti" / non si avanza bene). Limite di
tempo per domanda **opzionale** (scelto in creazione); vince chi ne azzecca di più, **a parità
conta il tempo minore** (poi l'ordine di arrivo).

**File:** `services/quiz_service.py` (DB) e il pacchetto **`handlers/quiz/`**, diviso per fase
attorno a un unico `router` condiviso in `_shared.py`: `creation.py` (FSM di creazione),
`editing.py` (modifica domande), `lifecycle.py` (avvio/lista/chiusura/podio), `play.py`
(sessione privata, scadenze, risposte), `trying.py` (prova admin), `_native.py` (presentazione
Telegram condivisa), `services/quiz_poll_service.py` (delivery/risposte persistenti). `__init__.py` è la superficie
pubblica — `open_quiz`, `close_quiz`, `start_quiz_creation`, `start_quiz_session`,
`start_quiz_try`, `router` — quindi chi importa continua a scrivere `from handlers.quiz import …`.
**L'ordine degli import in `__init__.py` è l'ordine di registrazione degli handler** su quel
router, identico a quello che le sezioni avevano nel file unico (47 handler, verificato).

### Creazione

FSM admin in privato (redirect dal gruppo con deep-link `create_quiz`, oppure dall'hub Eventi
`EventCb(action="new", task_type="quiz")` (packed `ev:new:quiz:`) che passa `creator_id`
esplicito perché lì `message.from_user` è il bot): titolo →
descrizione → **premi** → **timer opzionale** → **mescolamento** → loop domande {testo → opzioni (una per riga, 2–10) → opzione corretta
(inline) → spiegazione opzionale} → **riepilogo** {➕ Aggiungi · 🗑 Rimuovi ultima · ✅ Pubblica}.
A fine: quiz `ready`.

- **Premi**: schermata `prize_mode` con ⚡ Consigliati (default da settings) · ✏️ Personalizza · 🚫 Nessuno.
  In personalizzato si impostano 1°/2°/3° e la **consolazione (4°)**; il `prize_min` è **derivato**
  (`quiz_service.participation_floor`). Il quiz viene creato (`create_quiz`) a fine flusso premi.
- **Navigazione**: ogni step ha «⬅️ Indietro» (`QuizNewCb(action="back").pack()`,
  `quiz_new:back::`, dispatch via `_BACK_PROMPTERS` per stato);
  «⬅️ Riepilogo» quando si aggiungono altre domande. «🗑 Rimuovi ultima» → `quiz_service.delete_last_question`.
  Il riepilogo accetta solo gli stati `waiting_question_text`/`reviewing`; un vecchio
  pulsante fuori flusso viene risposto senza query o modifiche alla FSM corrente.
  L'esistenza di `quiz_id` intero e della bozza `draft` viene verificata prima di
  impostare `reviewing`, anche se Redis ha perso i dati o la bozza è stata eliminata.
- **Hardening**: handler di input gated `IsAdminFilter()`/`IsAdminCallbackFilter()`.
- **Limiti di lunghezza**: costanti in `handlers/quiz/_shared.py` — `_MAX_TITLE` (256), `_MAX_DESC`
  (1024), `_MAX_QUESTION` (300), `_MAX_OPTION` (100), `_MAX_EXPLANATION` (200). **Unica fonte di
  verità**: i prompt le interpolano e i validatori le applicano, così il limite annunciato non può
  divergere da quello imposto. Le opzioni sono poll nativi: nessun taglio di display.
  Lunghezze in unità UTF-16 come Telegram, incluse emoji; spiegazioni con al massimo due a capo.
  Le spiegazioni legacy con più a capo sono mostrate su una riga, senza tagli o riscritture DB.
  L'input oltre il limite viene **rifiutato** (`_too_long` →
  `"<len>/<cap>"` + di quanto accorciare; `_options_error` per conteggio + lunghezza per-opzione,
  indica *quale* opzione sfora), **mai troncato in silenzio**: un testo tagliato si scopre a quiz
  già pubblicato. Vale sia in creazione sia in modifica (`QuizEditStates`). I `[:N]` rimasti in
  `quiz_service` sono solo la **rete di sicurezza** allineata alle colonne DB.

### Modifica domande

Dal dettaglio di un quiz `ready`, «✏️ Modifica domande» apre la domanda iniziale con
`QuizEditCb(action="nav", quiz_id=<id>, index=0)`. Tutto il namespace `quiz_edit` è tipizzato:
`noop`, `cancel` e `redo_skip_explanation` non trasportano coordinate; `nav`, `text`, `options`,
`explanation` e `redo` richiedono `quiz_id` e `index`; `correct` porta il solo `index`, perché la
domanda è già nel contesto FSM. Ogni handler verifica le coordinate che consuma prima di chiamare
servizi o cambiare stato. I nomi delle azioni rimpiazzano le vecchie abbreviazioni di payload
manuali (`opts`, `expl`, `redoskipexpl`), senza cambiare prompt, stati, commit o le guardie
`ready` del servizio.

### Prova admin (dry-run, §19.b)

Un admin può **giocare un quiz `ready`** — dopo «✅ Pubblica», prima di avviarlo — per verificare
testi, opzioni e spiegazioni sul campo. Ingressi: bottone «🧪 Prova il quiz» nel messaggio «Quiz
pronto!» e «🧪 Prova» nel dettaglio dell'hub Eventi.

**Invariante:** la prova è **interamente in memoria** (`_TRY: dict[(quiz_id, admin_id), _TryCtx]`) e
**non scrive nessuna riga `quiz_answers`**. Quindi non può raggiungere podio, premi, XP o
`game_podiums`: l'isolamento è **strutturale**, non un filtro nelle query. Non scrive nemmeno
`quiz_polls` o timer persistenti: il `poll_id` della prova vive nel contesto `_TryCtx`.
Il presenter `_native.send_question` è identico al gioco reale, senza timer; marker 🧪 nella
descrizione. `QuizTryCb(start|stop)` resta per avvio/uscita; le risposte passano dal dispatcher
`poll_answer` e verificano nuovamente i diritti admin. La vecchia azione `answer` è solo un
avviso di tastiera superata, mai un ingresso al recorder. Il riepilogo conferma zero premi/XP.

> **Identità dell'attore — `admin_id` esplicito.** `start_quiz_try` riceve `admin_id` come
> parametro **obbligatorio, senza default**, e **non** lo deriva mai da `message.from_user`: il
> bottone «🧪 Prova» vive sempre su un messaggio inviato dal *bot*, quindi lì `from_user` **è il
> bot** (stessa trappola dell'azione `EventCb(action="new", task_type="quiz")` col `creator_id`).
> Un bug reale: la prova finiva in `_TRY`
> sotto l'id del bot mentre `cb_try_answer`/`cb_try_stop` la cercavano sotto quello dell'admin →
> ogni risposta rifiutata con «Prova scaduta» e la voce orfana mai ripulita. **Regola: nei flussi
> avviati da callback, l'identità viene solo da `callback.from_user`**, propagata esplicitamente.
> Corollario per i test: esercitare i **veri entry point** (`cb_try_*`) con un messaggio autored
> dal bot — un fake message intestato all'admin è una forma che in produzione non esiste e maschera
> proprio questa classe di bug (`tests/integration/test_quiz_try.py`).

### Avvio & gioco

- `open_quiz(bot, session, quiz_id)`: annuncia nel gruppo (bottone deep-link `trivianerd_<id>`) **poi**
  mette il quiz `running` (se l'annuncio fallisce resta `ready`). Usato da `/avvia_trivianerd`, dall'hub Eventi
  (`EventCb(action="start", task_type="quiz", item_id=<id>)`, con conferma `action="askstart"`)
  e dallo scheduler. Caller committa. **`/trivianerd` (admin)**
  non avvia più con un tap: mostra la lista gestione dell'hub (`QuizType.render_list`).
- Ogni utente apre `?start=trivianerd_<id>` (anche il vecchio `quiz_<id>`) → `start_quiz_session`: poll **quiz nativo non anonimo**
  individuale in privato, `allows_revoting=False`, `protect_content=True`. Domanda invariata
  (300 caratteri); progresso nella descrizione, opzioni complete (100). Risposta corretta
  rimappata nell'ordine casuale del giocatore; Telegram mostra feedback/spiegazione.
- `quiz_polls` conserva token, giocatore, domanda, mapping degli indici, poll/message id,
  istante iniziale e deadline. Claim con lease 60s, commit **prima** dell'invio, attach fenced
  e altro commit. Un doppio start riprende il poll aperto, mai un timer nuovo. Un invio incerto
  conserva il lease; dopo 60s una ripresa può ritentarlo. Nel raro crash fra invio e attach può
  rimanere un poll orfano: i suoi voti sono ignorati, mai attribuiti ad altra domanda/partita.
- Lock padre `Quiz` prima della delivery: risposta e chiusura si serializzano. Consumo condizionale
  `open→answered` + `record_answer` nella stessa transazione. Owner, ordine, opzione singola,
  stato running e token verificati; né duplicati né tastiere pre-deploy possono cambiare il podio.
- Unico dispatcher `handlers/poll_vote.on_poll_answer`: quiz reale → prova admin → sondaggi
  ricompensati, senza catch-all concorrenti che inghiottano gli update. `poll` chiuso senza voti
  fa avanzare subito; con voti attende il `PollAnswer` autenticato. `ScheduledTask(quiz, action=expire,
  internal=True, poll_token)` recupera la scadenza dopo 3s di grace + intervallo scheduler in caso
  di update perso/restart. Nessuna task asyncio per domanda; timer visibile gestito da Telegram.
  Riaprire il quiz in quei 3s mostra che il poll è chiuso ma aspetta l'esito: non
  può registrare un timeout prima del task e scartare un voto già in viaggio.
  I voti non hanno timestamp del tap: il tempo è misurato alla ricezione, bounded al limite;
  un update oltre la grace può perdere la gara col timeout. Mai dedurre correttezza dai soli conteggi.
- Reset/delete cancellano esplicitamente le delivery (anche SQLite). Token diversi impediscono
  ai poll della partita precedente di rispondere nella nuova. Invio/avanzamento post-commit
  best-effort: dopo un'interruzione si riprende dal deep-link senza cancellare risposte valide.

### Podio & premi

- `podium(quiz_id)`: solo i **finisher** (hanno risposto a tutte le domande), ordinati per
  **corrette DESC, poi tempo di completamento ASC** (più veloce avanti), con il `finished_at`
  (ordine di arrivo) solo come ultimo spareggio. Il `completion_seconds`/`completion_ms` è la
  **somma dei tempi-risposta per domanda** del singolo utente (include la 1ª domanda, vale anche
  con **una sola** risposta; `None` solo senza risposte), **non** il tempo dall'avvio admin
  (`Quiz.started_at`). `user_completion_seconds(session, quiz_id, uid)` per il messaggio di fine partita.
- `award_prizes(quiz_id)` — due modalità (premi **mintati** via `economy_service.credit` `quiz_reward`,
  niente prelievo da un pot):
  - **Esplicita** (se almeno uno tra `prize_first/second/third/consolation` > 0): podio 1°/2°/3° →
    importi espliciti; dal 4° in giù **consolazione a scendere** `consolation_amounts(n, top=prize_consolation,
    floor=prize_min)` — funzione **pura**: scala lineare da `top` (4°) a `floor` (ultimo), non crescente,
    tutti ≥ floor. Solo finisher.
  - **Legacy** (altrimenti, se `prize_coins` > 0): pool diviso top-3 `_PRIZE_SPLIT` 0.5/0.3/0.2 (resto al 1°) —
    comportamento **invariato** per i quiz vecchi.
  - XP (`_grant_xp`, evento uncapped): `quiz_xp_participation` a chiunque abbia ≥1 risposta,
    `+quiz_xp_per_correct` per corretta, `+quiz_xp_podium_first/second/third` ai primi 3.
- `claim_close(quiz_id) -> str | None`: porta un quiz da `running` a `finished` in **una `UPDATE`
  condizionale** e dice se è stata *questa* chiamata a farlo (`None`) o cosa l'ha bloccata (lo stato
  corrente, oppure `QUIZ_MISSING`). Al massimo un chiamante può ricevere `None`: è quello che rende
  sicuro pagare i premi subito dopo. **La transizione è la guardia** — controllare lo stato e
  ribaltarlo dopo sarebbe un read-then-write, e il quiz è spesso già in cache (§22).
- `close_quiz(bot, session, quiz_id) -> (ok, msg)`: helper condiviso da `/chiudi_trivianerd` **e** dall'hub Eventi
  (`EventCb(action="close", task_type="quiz", item_id=<id>)`, con conferma `action="askclose"`)
  → `claim_close` → `award_prizes` → annuncio podio (🎖️ per le consolazioni). Un quiz `finished`
  resta gestibile nell'hub: `action="reset"` («Riproponi») lo riporta a `ready`, `action="del"`
  lo elimina; entrambe le forme complete conservano `task_type` e `item_id`.
- `format_prize_summary(quiz)` riassume i premi nelle schede/annunci.

### Regole

- Stati quiz: `draft → ready → running → finished`.
- Play in **privato**, con un poll diverso per ciascun giocatore; mai un quiz condiviso nel gruppo.
- Service no-commit (§5): commit negli handler. `open_quiz` annuncia prima di flippare lo stato.

---

## 19.b Guess The Game & Sound Quest (privato, giudizio AI)

Eccezione opt-in: **[Fuori campo](docs/fuori-campo.md)** usa lo stesso round e giudice, ma non il media privato
intero né payout/XP/trofei. `focus_cell IS NULL` conserva la semantica classica. Nessun listener HTTP senza
`FUORI_CAMPO_APP`. L'API verifica dati di lancio firmati e recenti, membership stretta, ban/onboarding, gruppo
effettivo e privilegi admin sul setup. Solo l'handler committa; nessun lock o transazione sulla chiamata AI.

Indovinare un videogioco da un'**immagine** (`guess`) o da un **audio** (`sound`). Creati e
gestiti solo da admin, giocati **in privato**. Vince chi ci arriva in **meno tentativi**; a
parità conta il **tempo**.

**File:** `services/guess_service.py` (motore), `services/guess_judge.py` (giudizio),
`handlers/guess/` (`_shared` · `creation` · `lifecycle` · `play` attorno a un unico router),
`handlers/event_types/guess_type.py`. Tabelle: `guess_rounds` · `guess_sessions` ·
`guess_attempts`.

### Un motore, due giochi

I due giochi differiscono **solo** per il media salvato, il metodo Bot API che lo rimanda e le
etichette. Tutto il resto — tentativi, tempo, suggerimenti, giudizio, classifica, premi, XP,
trofei — è identico, quindi c'è **una sola spec parametrizzata su `kind`**, registrata due
volte in `register_builtin()`. Duplicarla significherebbe duplicare due volte un percorso che
paga monete. La differenza vive tutta in `_shared.KINDS`.

`kind` fa **triplo lavoro apposta**: chiave del tipo-evento, `ScheduledTask.task_type` e
`game_key` dei trofei (`guess`/`sound` erano già in `progress_service.GAME_LABELS`). Tre
stringhe che oggi coincidono, prima o poi divergono.

### Il giudice — quattro stadi, dal più economico al più costoso

1. **normalizzazione**: minuscolo, accenti, punteggiatura, romani→arabi, rumore di edizione
   (`Remastered`, `GOTY`, …), clip a 80 caratteri. **`x` non è nella tabella dei romani**:
   nei titoli una X isolata è quasi sempre un nome e non un dieci (Mega Man X, X-COM), e
   foldarla rendeva `Mega Man X` e `Mega Man 10` — due giochi diversi — identici. Il match
   locale è autoritativo e precede l'AI, quindi era un falso positivo **su un percorso che
   paga monete**. `Final Fantasy X` ↔ `Final Fantasy 10` passa dal giudice o da un alias: una
   chiamata API in più vale un pagamento sbagliato in meno;
2. **accettazione locale**: match esatto contro la risposta canonica **o** contro un alias
   scritto dall'admin ⇒ CORRETTA, **senza chiamare l'AI**;
3. **rifiuto per forma**: un titolo è corto (2–60 caratteri, ≤8 parole). Fuori da lì ⇒
   sbagliata, senza AI;
4. **il modello**, solo per il centro ambiguo, con il verdetto **in cache per
   `(round, risposta normalizzata)`**.

> **L'ordine non è un'ottimizzazione, è la garanzia.** L'accettazione locale viene prima ed è
> autorevole: il modello può solo *promuovere* un match mancato, mai ribaltarne uno riuscito.
> È questo che tiene il gioco giocabile con OpenRouter irraggiungibile — la risposta giusta scritta
> bene vince sempre. Gli alias dell'admin sono la rete di sicurezza, non una comodità.

Il **gate di forma** è una regola onesta («una risposta deve avere la forma di un titolo») che
si dà il caso coincida con il filtro anti-injection: i payload sono lunghi e prolissi, i titoli
no. Provato per mutazione: togliendolo, il payload arriva al modello.

La **cache dei verdetti** è prima di tutto **equità** — due giocatori che scrivono la stessa
cosa devono ricevere la stessa risposta. Che al secondo costi zero è il secondo motivo. Le
righe `unverified` **non** si mettono in cache: non sono un verdetto, sono l'assenza di uno, e
riusarle renderebbe permanente un singolo outage.

**Regola di sicurezza non negoziabile: l'output testuale del modello non raggiunge mai un
giocatore.** Si estrae esclusivamente l'enum `correct|series|wrong`. Lo schema JSON (`strict`, constrained
decoding su `openai/gpt-oss-*`) **non ha campi liberi apposta**: non c'è niente nella risposta
che possa riportare indietro la soluzione a chi provi a farsela dire.

`OPENROUTER_JUDGE_MODEL=openai/gpt-oss-120b` resta separato dal modello creativo.
Il modello resta invariato; prompt `guess-equivalence-v2`, schema `game-match-v2`.
`judge_equivalence` riutilizza `OpenRouterStructuredProvider` con temperatura 0,
schema enum strict, ZDR, tetti di prezzo e lane `openrouter_other`.
Non crea una seconda implementazione della contabilizzazione.

`series` conferma soltanto l'appartenenza alla stessa saga (serie generica o capitolo
diverso), mai una vittoria: `Verdict.correct` resta false, il tentativo conta e il
giocatore riceve un testo locale senza il titolo segreto. Una sola chiamata classifica
tutti e tre gli esiti. Il verdetto `series` viene persistito e condiviso dalla cache
del round; i vecchi `wrong` restano invariati. Gli alias admin mantengono la precedenza
autorevole, anche su un precedente `series`. Nessuna migrazione: la colonna è già String(16).

### Il budget di token del giudice — la regressione da non rifare

GPT-OSS ha reasoning obbligatorio: il limite include sia reasoning sia JSON.
32 token per la risposta più `OPENROUTER_REASONING_TOKEN_ALLOWANCE` (default 1024),
effort `low`, ragionamento escluso dalla risposta. Tutto il tetto è prenotato
prima della rete. Schema/parsing rifiutano numeri, booleani, enum sconosciuti, prose o campi extra.

### Quando il giudice non risponde

Un solo tentativo OpenRouter, senza retry applicativo: qualsiasi guasto porta a
`unverified`. Timeout/cancellazioni ambigui mantengono la prenotazione conservativa. Il tentativo **viene registrato ma non costa mai un tentativo vero** — non «fino
a un cap»: mai.

Il cap `guess_max_unverified` (default 3) esiste ancora ma fa un altro mestiere: limita
**quante risposte non giudicate accettiamo** prima di fermare il giocatore, non quante gliene
addebitiamo. Superato, si rifiuta **prima del giudice** («il giudice non risponde, i tuoi
tentativi sono salvi»).

> Le due alternative sono state valutate e scartate, e questo va letto prima di
> «semplificare»: **non registrare** il tentativo apre un canale di invio illimitato proprio
> quando il match locale è tutto ciò che resta fra un giocatore e la forza bruta;
> **contarlo comunque** addebita al giocatore un nostro 429. Registrare senza contare, con il
> cap sull'accettazione, chiude entrambe — la versione precedente (cap sul *rimborso*) chiudeva
> solo la prima, e oltre il cap addebitava al giocatore proprio il nostro guasto.

`attempts_used` e `unverified_count` restano **due contatori distinti** e non se ne può fondere
uno: il primo conta le righe e deve restare monotono perché guida `attempt_no`, che è parte
della chiave unica `(round, user, attempt_no)`. Il budget è la differenza.

### Tentativi, tempo, suggerimenti

- Il tentativo si **spende all'invio**, prima che il verdetto sia noto: è l'unica contabilità
  con cui un brute-forcer non può discutere.
- **L'ordine delle guardie è portante**: **comando** → cooldown → già risolto → scadenza →
  tentativi → **quota non-giudicati** → giudice. Un messaggio già rifiutato da una guardia non
  deve costare token OpenRouter. Otto test contano le chiamate al modello per tenerlo fermo — la
  mutazione che sposta il controllo tentativi dopo il giudice era passata verde prima che ci
  fossero.
- **Un comando (testo che inizia con `/`) non è mai un tentativo**: il filtro di
  `fsm_answer` lo esclude, lasciandolo ai veri handler (il return interno da solo
  consumava l'update e bloccava `/start`). Un nuovo `/start` privato libera solo
  `GuessPlayStates.answering` e la sua tastiera prima del dispatch del deep-link,
  senza toccare sessione, tentativi o timer nel DB e senza scartare altre FSM admin.
  Rientrare controlla subito la scadenza, con confine `now >= deadline`.
  Un vecchio «Esci» risponde anche fuori stato ma non cancella una nuova FSM.
- **Al giocatore vale la prima scadenza** fra orologio personale
  (`session.started_at + time_limit_seconds`) e chiusura del round (`closes_at`
  oppure `round.started_at + round_duration_seconds`). Entrambi gli orologi
  sono derivati da dati persistenti: rientrare non li azzera. Comandi pubblici,
  inline, ingresso e risposte rispettano la chiusura anche se il task non è ancora
  passato; solo il flusso di chiusura pubblica il risultato e assegna i premi.
  La scadenza si mostra come orario assoluto, non come conto alla rovescia.
- I suggerimenti stanno in JSON (`hints_json`), come `QuizQuestion.options_json`: piccoli,
  sempre letti insieme, mai interrogati da soli. Una soglia sopra il limite tentativi viene
  **rifiutata in creazione**: sarebbe un suggerimento che nessuno vede.
- La soglia si conta sui tentativi **giudicati** (`attempts_used - unverified_count`), non sul
  numero di riga. Agganciata ad `attempt_no`, un `unverified` che cadeva sulla soglia si
  mangiava il suggerimento e nessuno lo vedeva più: un suggerimento perso per un guasto nostro.
- **La durata del round è un campo suo** (`round_duration_seconds`), non si deriva dal tempo per
  giocatore: quell'orologio parte quando *ogni* giocatore apre il link, quindi non esiste un
  istante calcolabile in cui «sono scaduti tutti». La durata la decide l'admin, si vede nella
  scheda e **si annuncia nel gruppo** — una scadenza che nessuno conosce è un agguato.
- **Due modi di dire quando si chiude, mutuamente esclusivi.** Oltre alla durata relativa
  (`round_duration_seconds`, armata all'apertura = `now()+durata`), l'admin può fissare una **data
  assoluta** (`closes_at`, colonna `DateTime` nullable, istante scelto in creazione): la scheda
  accetta un numero di **secondi** *oppure* un `AAAA-MM-GG HH:MM` (stesso parser di `parse_run_at`;
  i token relativi `30m/2h/1d` sono **rifiutati** perché ambigui — «da ora» o «dall'avvio»?).
  `closes_at` **vince** sulla durata e la azzera (`create_round`). `_schedule_auto_close` arma il
  task su `closes_at` se presente, altrimenti su `now()+durata`, altrimenti niente (chiusura a
  mano). Poiché la data è fissa e l'avvio può arrivare dopo, **`open_round` rifiuta di avviare** un
  round il cui `closes_at` è già passato (prima dell'annuncio), invece di schedulare nel passato.
  Colonna nuova ⇒ voce in `_MIGRATIONS` (regola 9).

### Creazione: tre domande e una scheda

Si chiedono **solo titolo, media e risposta** — le uniche tre senza un default sensato. Tutto
il resto parte compilato da `settings` e si cambia con un tap.

Prima erano undici domande in fila **senza ritorno**: chi sbagliava la risposta alla terza
poteva solo percorrere gli otto step restanti o annullare e ribattere tutto. Su un form da
undici domande *quello* è il difetto — non la lunghezza — e la scheda è ciò che lo toglie: non
esiste più uno stato in cui qualcosa è sbagliato e non si può correggere.

Ogni campo opzionale vive in `creation.FIELDS` con la sua etichetta, il suo prompt, il suo
parser e il suo renderer. **Un solo handler di edit li serve tutti**: aggiungere un campo è una
voce di dizionario, mai uno stato nuovo e mai un handler nuovo. I quattro premi sono **un campo
solo** — quattro step per quattro numeri dello stesso tipo erano quattro occasioni di sbagliare
senza poter tornare al primo. La **descrizione** (`description`, colonna nullable, max 512) è uno
di questi campi opzionali: player-facing come il titolo (mostrata nell'annuncio nel gruppo e
all'avvio del gioco in privato), quindi non deve contenere la soluzione; «-» la salta o la
azzera, come le grafie alternative.

Costo strutturale: 12 stati FSM → **5**, 17 handler → **10**, 453 → **424** righe di codice
effettivo. La scheda doveva togliere codice, non aggiungerne.

La chiave del dizionario **è** la chiave in `state.get_data()`: niente mappatura da tenere
allineata. `apply` esiste per l'unica eccezione (i premi, che scrivono quattro chiavi).

**Dove sia arrivato il flusso lo decide `_step_prompt`, e solo lui.** La scheda si può
renderizzare **soltanto** quando le tre risposte obbligatorie ci sono: i suoi `show` leggono
`title`/`answer` dritti dai dati di stato. Chi manda l'admin «avanti» passa da `_ask_next`, che
o fa la domanda che manca o mostra la scheda. Il difetto che questo toglie: «Annulla» alla prima
domanda e poi «No, continua» renderizzava comunque la scheda — e avendo già messo lo stato a
`card`, lasciava il flusso dove **nessun handler di messaggi ascolta**. Si poteva solo annullare
davvero.

### La scheda è **un** messaggio, non un flusso

`_panel()` modifica **sempre lo stesso messaggio** (`card_message_id` in stato). Il prompt di
un campo sostituisce la scheda, il valore accettato la riporta, la pubblicazione la trasforma
nella conferma. Sullo schermo c'è **un solo pannello vivo**, sempre.

Non è cosmetica: la prima versione rimandava la scheda **e il media** a ogni render. Misurato
su 6 campi modificati:

| | prima | ora |
|---|---|---|
| messaggi nuovi | 12 | **0** |
| re-invii del media | 6 | **0** |

Sei upload di media in una chat sono un burst che Telegram rate-limita, ed è per questo che
«a volte il bot si impallava» modificando un evento. Il media si posta **una volta sola**,
quando viene scelto o sostituito (quell'eco resta la verifica del `file_id`, §19.b/Media), e
il vecchio si cancella: due media in chat e l'admin non sa più quale sia quello del round.

**L'unica eccezione è il media**, e per la stessa ragione: sostituirlo mette in chat due
messaggi nuovi (l'upload dell'admin e l'eco del bot), quindi una scheda modificata *sul posto*
resterebbe **sopra** di loro, fuori schermo. L'ultima cosa visibile sarebbe una foto senza
bottoni — «cambio l'immagine e poi non mi fa proseguire». Perciò `fsm_media` cancella il
pannello e lo **ripubblica sotto** il media (`card_message_id=None`). Resta un solo pannello
vivo: cambia solo dove sta. Negli altri campi il pannello resta ultimo perché il messaggio
digitato viene cancellato (`forget_message`), quindi lì non c'è niente da spostare.

Regola generale, valida anche in gioco: **un messaggio che non comanda più niente non resta
sullo schermo con i bottoni vivi.** In `play` ogni nuova risposta toglie la tastiera alla
precedente (`_reply`), così esiste un solo «🚪 Esci» premibile invece di uno per tentativo.
La pulizia è **best-effort e non può fallire rumorosamente**: è cosmetica, mentre il testo che
accompagna è il verdetto — un `edit` rifiutato perché il messaggio è vecchio non deve
trasformare una risposta corretta in un errore.

I controlli di gioco passano da `GuessPlayCb`: `quit` non porta dati
(`guess_play:quit:`), mentre `resume` porta l'id intero del round
(`guess_play:resume:<id>`). Il filtro replica il precedente `int()`: rifiuta, per esempio,
`1.0`, ma conserva segno e spazi che quel parser accettava. `resume` controlla comunque che l'id
opzionale sia presente prima di richiamare `start_guess_session`, `quit` non ne riceve né ne
richiede uno.

### I suggerimenti: nessuna sintassi, quindi niente da sbagliare

Prima si scriveva `3 | È uno sparatutto` a mano. Un separatore, un ordine degli argomenti e
un numero magico: **tre cose che un admin che non programma non ha motivo di indovinare**, e
tre modi di ricevere un errore invece di un suggerimento.

Ora i suggerimenti hanno una **schermata propria**: `➕ Aggiungi` → scrivi il testo → **scegli
il numero da una tastiera**. La soglia non viene più digitata, quindi non può essere
malformata: l'unico testo libero rimasto è il suggerimento, che vuole solo un controllo di
lunghezza.

`free_thresholds()` è la **sola** fonte dei numeri validi: la tastiera la renderizza **e** il
callback la ri-controlla. Non possono divergere, ed è questo che rende innocuo un
`guess_new:hint_at::99` costruito a mano o premuto su una schermata vecchia. Una soglia già
presa **non viene offerta** — e viene comunque rifiutata se arriva lo stesso.

I comandi della creazione passano da `GuessNewCb`: `edit` porta la chiave del campo e
`hint_at` la soglia intera. I segmenti opzionali restano espliciti (`guess_new:cancel::`),
così un payload vecchio o una soglia non numerica non raggiungono l'handler; una chiave o
una soglia assente viene invece rifiutata senza modificare lo stato del flusso.

> Le difese sul percorso della soglia sono tre e volutamente ridondanti, perché è un percorso
> che finisce in un round che paga monete: la tastiera offre solo numeri liberi; il callback
> li ri-valida (range, duplicati, tetto, testo pendente); la pubblicazione ripota un'ultima
> volta. La terza oggi non cambia niente — c'è perché un domani qualcuno tocchi
> `max_attempts` da un percorso nuovo senza sapere di questa regola.

**Il tetto dei tentativi è modificabile, quindi va ricontrollato quando cambia.** La soglia era
validata solo mentre la si scriveva: 10 tentativi, un suggerimento all'8°, poi «facciamo 3» e
restava un suggerimento che nessuno avrebbe mai visto — esattamente ciò che quel controllo
esiste per impedire. Ora abbassando i tentativi i suggerimenti irraggiungibili si tolgono, e
**lo si dice** sulla scheda: un effetto collaterale silenzioso su dati che pagano non è
accettabile.

Un testo scritto ma mai confermato con un numero viene **buttato uscendo dalla schermata**,
altrimenti un bottone-soglia rimasto in cronologia se lo attaccherebbe più tardi.

### L'attesa del giudice

Il giudice è una chiamata di rete che può durare secondi, e il silenzio si legge come «bot
rotto». Si usa `ChatActionSender.typing` di aiogram attorno alla sola chiamata al giudice:
parte subito, si spegne da sé quando il verdetto arriva.

Una **chat action** e non un messaggio «⏳ attendi» apposta: la cancella Telegram, quindi non
c'è niente da eliminare, niente che resti appeso se solleviamo, e nessun messaggio in più che
compete col verdetto subito sotto. `interval=4.0` e non il default 5.0 perché Telegram scade
l'azione a ~5s: i due valori uguali si rincorrono e l'indicatore lampeggia.

`media` è nella scheda ma **non** in `FIELDS`: il suo input è una foto o un audio, non testo,
quindi rientra da `waiting_media` invece che dall'editor condiviso.

### Media

Si salva il **`file_id` Telegram**, mai il file: il bot non tiene media su disco. In creazione
il bot **rimanda indietro il media**: quell'eco *è* la verifica che il `file_id` sia
ri-inviabile, fatta nell'unico momento in cui l'admin può ancora scegliere un altro file. Si
posta **una volta sola** — quando viene scelto o sostituito — e resta sopra la scheda: vederlo
accanto alla risposta è come ci si accorge di aver allegato il file sbagliato. Rimandarlo a
ogni render era il burst di upload che impallava il bot (§19.b/«La scheda è un messaggio»).

**Nel gruppo il media non si posta prima della chiusura.** Lo sposterebbe lì, dove la soluzione
si discute e giocare in privato smette di voler dire qualcosa. L'annuncio è un invito con
deep-link; il reveal (media + risposta) è sotto il podio. Un round che finisce senza vincitori
la risposta la rivela lo stesso.

### Stati, premi, chiusura

`draft → ready → running → finished`. Le due transizioni sono **UPDATE condizionali** e
`rowcount == 0` significa «gara persa» (§22): `claim_close` (`WHERE status='running'`) e il
claim del solve (`WHERE solved_at IS NULL`). Entrambe verificate per mutazione.

> Dopo un UPDATE con `synchronize_session=False` va fatto il **refresh delle sole colonne
> toccate** (`_sync_round_state`) — è la seconda metà della regola 3 di §22. Non è cosmetico:
> l'hub ri-renderizza il round subito dopo averlo chiuso, e un select per entità è servito
> dalla identity map, quindi senza refresh l'admin chiude e la schermata continua a dire «in
> corso».

Classifica competitiva (`standings`): **solo i risolutori**, ordinati per `(tentativi, tempo,
arrivo)` — usata per **trofei** (podio/last/sub30) e il conteggio «indovinati». Ma il **payout**
e l'**annuncio** usano `full_standings` = **tutti i partecipanti** (chi ha ≥1 tentativo): i
risolutori davanti, poi i non-risolutori (per sforzo: più tentativi avanti, poi arrivo).

**XP (`_grant_xp`) — incondizionato, identico al trivia** (`quiz_service._grant_xp`): non dipende
dai premi in monete. `guess_xp_participation` (**20**) a **ogni partecipante** (≥1 tentativo) +
`guess_xp_solved` (**10**) a chi indovina + **bonus podio** `guess_xp_podium_*` (**50/30/20**, gli
stessi valori del quiz) ai top-3 risolutori. Anche un round senza premi in monete concede l'XP.

**Monete (`award_prizes`) — gated sui premi configurati**:
- **Risolutori — classifica invariata.** Il **podio 1°/2°/3° è riservato ai risolutori**
  (`podium_n = min(3, n_solver)`, un non-solver non lo raggiunge mai), e la **consolazione a
  scendere** (scala condivisa `services/prizes.py`, la stessa del quiz) da `prize_consolation` fino
  a `prize_min` copre i **soli risolutori** oltre il podio.
- **Non-risolutori — importo fisso, solo se il round ha premi.** Ognuno riceve `guess_nonsolver_coins`
  (default **25 🪙**, kind `participation`), pagato **solo** quando `has_prize(round_)` è vero: un
  round senza premi (`0 0 0 0`) **non** dà monete a chi non ha indovinato (ma l'XP sopra sì). Così
  «chi indovina è sempre più in alto», e chi non indovina prende un riconoscimento fisso col montepremi.

Il **minimo garantito** (`prize_min`, floor) è **derivato** (`services.prizes.participation_floor`)
dallo shared `quiz_participation_floor_*` (`floor_min` default **25**): vale per quiz **e**
guess/sound. L'annuncio (`_podium_text`) mostra l'intera classifica, con i CoInn e il segno «non
indovinato» per chi non ha risolto (🏆 podio, 🎖️ tutto il resto). Ledger:
`TransactionType.quiz_reward`, riusato apposta — è già «premio di un gioco della community».

La **scheda admin mostra la risposta e le ultime risposte scartate**: è l'unico modo per
accorgersi che il giudice ha rifiutato qualcosa che doveva accettare, perché un giocatore che
perde ingiustamente non lo dice a nessuno.

### Correggere il giudice a round aperto (`handlers/guess/editing.py`)

Leggere le risposte scartate serve a poco se poi non si può fare niente. Dalla scheda,
**«🔤 Aggiungi grafie»** (`guess_alias:add:<id>`, stati `ready` e `running`) apre un'unica
domanda: le grafie da accettare, una per riga, dallo stesso parser della creazione
(`creation._parse_aliases`, stesso cap). `guess_service.add_aliases` le appende deduplicate
**per forma normalizzata** (quindi «DOOM 1993!» non entra due volte) e si ferma alla larghezza
della colonna (`aliases_json` è `String(1024)`: un write più lungo è un errore su Postgres, non
un troncamento silenzioso), riportando quante ne ha scartate.

I controlli della correzione passano da `GuessAliasCb`: `add` porta l'id intero del round e
`cancel` non ne porta uno. Un id non numerico si ferma nel filtro; un payload `add` senza id
non cancella né modifica il flusso FSM già aperto.

**Vale solo in avanti, ed è la scelta.** Un alias è consultato **prima** della cache dei verdetti
(§19.b, stadio 2 → stadio 4), quindi dal momento in cui c'è vince chi lo scrive — compreso chi
era stato scartato, se riprova. I tentativi già giudicati restano come sono: ri-giudicarli
sposterebbe un podio eventualmente già annunciato e pagato. Non è una lacuna da colmare più
avanti: è il confine fra correggere il futuro e riscrivere il passato.

Disponibile anche su un round `ready`: dopo la creazione era l'unico campo senza più una strada
per tornarci, se non eliminare il round e rifarlo.

### Regole

- Nuovi media: una voce in `_shared.KINDS` e una in `_SENDER_BY_KIND`, **mai** un `if` nei
  chiamanti. `send_media` risolve **solo** il metodo che serve, da whitelist.
- La chiusura automatica riusa `task_type = kind` con `payload.action = "close"` — lo stesso
  pattern della finestra scommesse (§20). **Nessun task-type nuovo.** Il task lo crea
  `open_round` (armato su `closes_at` assoluto se scelto, altrimenti su `now()+round_duration_seconds`);
  `close_round` e `delete_round` lo **cancellano**, altrimenti lo scheduler più
  tardi trova un round già `finished` e logga un fallimento per una cosa andata bene.
  *(Il ramo esisteva da sempre ma nessuno creava il task: era codice morto documentato come
  funzionante — controllare che un ramo sia raggiungibile, non solo che sia scritto.)*
- Deep-link `guess_<id>` / `sound_<id>` **pubblici** (§9): li gioca chiunque nel gruppo, quindi
  non c'è nessun re-check `is_admin` da dimenticare. Il bottone «🔄 Riprendi» dopo l'uscita
  rientra dalla **stessa porta** (`start_guess_session`), che possiede tutte le guardie: una
  seconda copia sarebbe un secondo posto dove dimenticarne una.
- Service no-commit (§5). `open_round` annuncia **prima** di flippare lo stato; `close_round`
  rivendica la chiusura **prima** di pagare e committa i premi **prima** di annunciare.
- Alla chiusura **media e podio stanno in due `try` separati**: il reveal è un di più, il podio
  è l'annuncio che la gente aspetta. Insieme, un `file_id` morto si portava via anche il podio —
  premi pagati e gruppo mai informato di chi avesse vinto.

---

## 20. Scheduling (quiz / sondaggio / scommessa / gioco segreto)

Telegram Bot API **non** permette di schedulare poll → scheduler in-process DB-backed.

**File:** `services/schedule_service.py` (DB + `parse_run_at`), `handlers/schedule.py`
(comandi + FSM + `scheduler_loop`/`execute_task`).

- `scheduler_loop(bot)` avviato in `main()` con `asyncio.create_task` prima di `start_polling`; ogni
  `scheduler_poll_interval`s scopre gli ID scalari con `due_task_ids`, chiude la sessione di
  discovery e apre una **sessione indipendente per ogni task**. `get_due_task` ricontrolla
  esistenza, stato pending e scadenza prima dell'esecuzione: task cancellati, spostati o
  eliminati dopo la discovery vengono saltati. Ordinamento stabile per data e ID.
  > **Sta in `handlers/` di proposito, non per sbaglio.** Sembra un daemon collocato male, ma
  > `execute_task` dispatcha sul registro `handlers/event_types`, e quegli spec **importano
  > funzioni degli handler** (`handlers.quiz.open_quiz`, `handlers.betting.start_bet_creation`, …)
  > e costruiscono tastiere inline: sono presentazione. Spostare il loop in `services/` farebbe
  > importare `handlers` da `services`, cioè un'inversione di layering vera in cambio di uno
  > smell estetico. Non farlo senza prima spostare `event_types`.
  >
  > Un rollback invalida **tutti** gli oggetti ORM della sessione, anche con
  > `expire_on_commit=False`: precaricare la lista di task e poi passarli allo stesso
  > executor può causare `MissingGreenlet` già leggendo `task.id` del task successivo.
  > Non basta catturare i metadati del solo task corrente. Fra task si conservano solo
  > ID primitivi; anche gli hook post-commit restano nella sessione del rispettivo task.
  > `_run_due_task` cattura ID/creator/retry prima del rischio, fa rollback prima degli
  > UPDATE scalari di esito e notifica con primitivi **dopo il commit**, senza rileggere
  > oggetti invalidati. Il loop isola anche errori inattesi di caricamento/esecuzione:
  > conserva il task ritentabile e prosegue con gli altri ID. Nessun nuovo claim distribuito
  > o lock del task attraverso rete; idempotenza e lock degli aggregati restano invariati.
  > Regressioni su sessioni SQLite e PostgreSQL reali:
  > `test_scheduler_batch_isolation.py` (errore, skip, retry, rollback dell'hook), oltre a
  > `test_scheduler_failure_path.py` e `test_scheduler_loop.py`.
- `parse_run_at(text)`: assoluto `AAAA-MM-GG HH:MM` o relativo `30m`/`2h`/`1d` → **UTC naive**
  (timezone `scheduler_timezone`). Rifiuta orari passati.
- `execute_task` non ramifica per tipo: valida il `group_id`, poi **delega a
  `event_types.get(task.task_type).execute_scheduled(...)`** (tipo ignoto → `RuntimeError`). Le spec:
  `bet` → `activate_event` (o `create_event` da payload legacy) + annuncio gruppo, **oppure** auto-lock
  se `payload.action == "lock"` (chiude la finestra puntate → `locked`); `quiz` →
  `open_quiz` (annuncia + apre); `poll` → `bot.send_poll` nel gruppo. Le spec **non committano** (il
  `scheduler_loop` committa dopo `mark_done`/`mark_failed`). `twentyq` usa `start`, `close` ed
  `expire`: terminalizza in transazione, restituisce il publisher post-commit e rende i duplicati
  o gli stati già terminali `TaskSkip`.
- `parse_duration(text)` (30m/2h/1d → secondi): **durata** relativa (non un istante), usata dallo step
  finestra puntate. **Cappata a 365 giorni** insieme a `parse_run_at`, tramite l'unico helper
  condiviso `_rel_seconds` — entrambe alimentano aritmetica che va in overflow su input assurdo
  (`parse_run_at` → `datetime + timedelta` = `OverflowError`, che nessun handler intercetta;
  `parse_duration` → `betting_window_seconds`, colonna int32 = «integer out of range» su Postgres,
  **dopo** che l'utente si è già sentito dire che la scommessa era creata). Il cap sta nell'helper
  e non nelle due funzioni proprio perché nessuna delle due possa dimenticarlo.
  La chiusura automatica di una scommessa è un `ScheduledTask` `bet` con
  `payload.action="lock"` armato all'apertura (§18.2) — stesso registry, nessun task-type nuovo.
- **Factory e wire format del flusso:** `handlers.callbacks.SchedCb` dichiara
  `action: str`, `key: str | None = None`, `item_id: int | None = None`; anche qui `.pack()` conserva
  i separatori dei campi opzionali. Le forme spedite sono `sched:cancel::`,
  `sched:cancel_yes::`, `sched:cancel_no::`, `sched:act:<start|close>:`,
  `sched:type:<event-type>:`, `sched:pick:<event-type>:<item-id>` e
  `sched:del::<scheduled-task-id>`. `key` indica il tipo o l'azione schedulabile; `item_id` indica
  l'item da programmare per `pick`, ma la riga `ScheduledTask` da annullare per `del`. La factory
  sposta validazione e conversione nel filtro e impedisce che handler e produttori ricostruiscano
  la grammatica con `split(":")` e concatenazioni divergenti.
- **Programmare la chiusura, non solo l'avvio.** Un tipo che dichiara `closable = True` (oggi `quiz`,
  `guess`, `sound` — poll e bet no: il loro `close_now` è `None`) fa chiedere **cosa** programmare prima
  dell'orario: `SchedCb(action="act", key="start" | "close")` (packed
  `sched:act:start:` / `sched:act:close:`). Gli altri tipi vanno dritti al run-at, perché una
  domanda con una sola risposta possibile non è una domanda. La chiusura è lo **stesso `task_type`** con
  `payload.action="close"` — identico al `lock` delle scommesse e all'auto-close del guess: **nessun
  task-type nuovo**, nessuna colonna nuova. L'avvio resta senza payload. Ogni spec `closable` gestisce
  quel payload nel proprio `execute_scheduled` (`close_quiz`/`close_round` → `TaskSkip` se non era in
  corso: chiuso a mano o mai avviato è comunque lo stato voluto, non un errore). `/programmati` etichetta
  ogni task «▶️ Avvio» o «🏁 Chiusura» — su un item con entrambi pendenti è la differenza fra annullare
  quello giusto e quello sbagliato.
- Comandi: `/programma` (scegli un evento già creato → cosa → orario run-at), `/programmati` (lista + annulla, **solo privato**),
  `/sondaggio` (**crea** un sondaggio salvato, poi «Avvia ora / Programma» — come quiz/scommesse, mai
  pubblicato all'istante; **solo in privato**: nel gruppo manda il deep-link `create_poll`, §9;
  riusa `events.start_poll_creation`). Gating a **livello di router** (§8):
  `schedule.router` monta `IsAdminFilter`/`IsAdminCallbackFilter` alla radice, così ogni handler
  (anche quelli guidati solo dallo stato FSM) richiede l'admin.
  `/programmati` nel gruppo mostra solo il deep-link, con nuovo check admin all'apertura;
  i vecchi callback di lista/dettaglio/annullamento nel gruppo rispondono senza leggere o mutare task.
- I `ScheduledTask` sono **persistiti** → sopravvivono al restart.

---

## 21. Docker & Compose

`Dockerfile` (src-layout): `COPY src/ ./src/` → `CMD ["python", "src/main.py"]` (mette `/app/src` sul
path). Utente non-root `botuser`; `/app/data` creata per il fallback SQLite. `.dockerignore` tiene fuori
`.env`, `.venv`, `tests/`, cache, docs.

```yaml
services:
  db:    postgres:16-alpine  (healthcheck pg_isready)
  redis: redis:7-alpine      (healthcheck ping)
  bot:   build . + image ${BOT_IMAGE:-gaming-community-bot:local} + env_file .env
networks: { bot_network: bridge }   # ← dichiarazioni top-level OBBLIGATORIE
volumes:  { postgres_data }         #   (sono referenziate dai service)
```

- `image:` sul service `bot` usa `${BOT_IMAGE}` → in produzione punta all'immagine GHCR pubblicata da CI
  (`docker compose pull`); in dev resta `build: .`. Tag: `:latest` (HEAD main) o `:1.2.3` (release
  immutabile) in prod, `:latest-test` (HEAD test) in staging — vedi §23 (CI/CD a due branch).
- `networks`/`volumes` **devono** essere dichiarati a top-level: i service li referenziano, senza
  dichiarazione `docker compose config` fallisce.

La `.env` deve contenere almeno:
```
BOT_TOKEN=...
DB_URL=postgresql+asyncpg://user:password@db/gamingbot
GROUP_ID=-100xxxxxxxx
ADMIN_IDS=123456789,987654321
DAILY_REWARD_COINS=100
FSM_STORAGE=redis
REDIS_URL=redis://redis:6379/0
OPENROUTER_API_KEY=...                 # unica chiave LLM runtime, mai pubblicarla
OPENROUTER_CHAT_MODELS=z-ai/glm-5.3-flash
OPENROUTER_FUN_MODELS=z-ai/glm-5.3-flash
OPENROUTER_JUDGE_MODEL=openai/gpt-oss-120b
TWENTYQ_OPENROUTER_MODEL=z-ai/glm-5.3-flash
AI_MONTHLY_BUDGET_USD=5.00
TWENTYQ_OPENROUTER_BUDGET_USD=4.00
OPENROUTER_OTHER_BUDGET_USD=1.00
# Senza AI: match esatti e alias dei giochi continuano a funzionare localmente.
# Backup & export (§25) — tutto opzionale. Senza i 3 TELEGRAM_* l'archivio chat
# è disattivato (lo state export funziona comunque, non serve Telegram).
# TELEGRAM_API_ID=1234567               # da my.telegram.org
# TELEGRAM_API_HASH=...
# TELEGRAM_SESSION=...                  # StringSession da scripts/login_telethon.py (SENSIBILE)
```

Il volume `./backups:/app/backups` (compose) persiste gli artefatti tra i restart;
`backups/` e `*.session` sono in `.gitignore`/`.dockerignore`.

---

## 22. Regole di sviluppo

1. **Non usare `session` come chiave di injection** — sempre `db_session`
2. **Non usare `get_settings()`** — sempre `from config_data.config import settings`
3. **Non aggiungere `pg_insert`** — usare select + conditional add (cross-DB)
4. **I service non committano** — il commit è del handler. Sole eccezioni documentate in §5:
   audit acquisti e ledger/cap AI con sessioni tecniche indipendenti
5. **`from __future__ import annotations`** in tutti i file che usano `X | Y` type union
6. **`MessageEntityType`** viene da `aiogram.enums`, non da `aiogram.types`
7. **Shop = solo cosmetici**: nuovi tag si aggiungono nel CSV `data/shop_cosmetics.csv` (catalog_loader), **non** in codice; nessun item può conferire permessi Telegram reali (anti-escalation)
8. **`admin_betting.router` deve stare prima di `betting.router`** nel `main.py`
9. **`common.router` deve stare per ultimo**
10. **Non aggiungere colonne a `User` senza aggiornare `badge_service.check_and_award_milestones`**
11. **Comandi admin** non vanno in `_PRIVATE_COMMANDS`/`_GROUP_COMMANDS` — solo nella sezione admin di `/help`
12. **Chiamate LLM** solo via `aiohttp` async attraverso `ai_service`; **nessun** campo di moderazione
    nel payload. Runtime solo OpenRouter; contesto gruppo solo su policy ZDR + `data_collection=deny`; paid call solo dopo
    prenotazione atomica in `ai_budget`
13. **Azioni admin mutanti** (valuta/moderazione) → sempre `admin_service.log_action` prima del commit
14. **Service no-commit** vale anche per `admin_service`/`quiz_service`/`schedule_service`; `moderation_service` non tocca il DB (solo Bot API)
15. **Check admin inline** sempre via `filters.admin_filter.is_admin` (mai `user.id in settings.admin_ids` diretto) — include gli admin Telegram del gruppo
16. **Comandi AI** passano sempre dal cooldown (`_check_cooldown`); admin esenti
17. **Timestamp scheduler** in UTC naive (`schedule_service.utcnow`); orari schedulati via `parse_run_at`
18. **`User.xp` si muta solo via `xp_service`** (mai `user.xp += …` negli handler/altri service); le sorgenti `capped` rispettano il tetto giornaliero. Assegnazione/airdrop/set XP **solo admin** + `log_action`
19. **Cataloghi CSV** (`catalog_loader`) letti solo all'avvio, con **fallback ai default**: non assumere mai che un file esista; valida e salta le righe malformate
20. **Escaping HTML obbligatorio**: ogni stringa **user-controlled** interpolata in un messaggio `ParseMode.HTML` passa da **`utils.text.esc`** (full_name, username, cosmetic_tag, titoli/descrizioni/opzioni scommesse, testi/risposte quiz, motivi warn, audit detail, query di ricerca, ecc.). I service e il DB restano **raw** — l'escaping è solo presentation layer. Testi dei **bottoni inline** e domande/opzioni dei **poll** non sono HTML-parsed → niente `esc`.
21. **Mai `settings.group_id` a runtime**: usare **`group_registry.get_group_id()`** (id effettivo, §13). Solo `config.py`, lo startup in `main()` e `group_registry` stesso toccano il setting.
22. **Le mutazioni di denaro/XP/stato non si decidono in Python: si decidono in SQL.** Il check va nella `WHERE`, l'aritmetica nella `SET`, e `rowcount == 0` significa "gara persa". `economy_service.credit/debit` richiedono **`amount > 0`** (eccezione `ValueError`).
    > ⚠️ **Un lock NON basta, ed è misurato.** `with_for_update` prende un lock vero su Postgres, ma se la riga è già nella identity map SQLAlchemy restituisce **l'istanza in cache con i valori vecchi** (`expire_on_commit=False`): il lock protegge una riga, non il numero su cui stai decidendo. Il check-then-write passa due volte. Erano 9 gare rosse in `tests/integration/test_money_concurrency_pg.py`; oggi sono **verdi e sono le guardie di regressione** — girano solo con `TEST_PG_URL`, e su SQLite una gara a due sessioni non è nemmeno esprimibile.
    >
    > Cosa rende una riga "già in cache": **un chiamante che tiene l'entità in una variabile** attraverso la chiamata al servizio. La identity map usa riferimenti **deboli**, quindi `DbSessionMiddleware._upsert_user` **non** avvelena la sessione (carica e scarta → garbage collected), e leggere un valore scartando l'oggetto è sicuro. Il pattern pericoloso è quello di `bet_type._auto_lock`: `event = await get_event_detail(...)` → controlla `event.status` → `lock_event(...)` col riferimento ancora vivo.
    >
    > **Le tre regole operative:**
    > 1. **Leggi le colonne, non le entità.** `select(Wallet.coins)` non può essere servita dalla cache, `select(Wallet)` sì. Vedi `economy_service._balance`.
    > 2. **Scrivi in SQL, relativo dove puoi.** `coins = coins + :delta` somma; `wallet.coins += x` sovrascrive con un valore calcolato da una base che potrebbe essere vecchia. Per le transizioni di stato, mettile nella `WHERE`: `claim_close` (quiz), `lock_event`/`resolve_event` (bet), `claim_daily`.
    > 3. **`.execution_options(synchronize_session=False)` sempre**, poi `await session.refresh(obj, [colonne])`. Il default riscrive in cache un valore derivato dalla copia stale (misurato: cache=100, DB=500, `coins - 10` lascia DB=490 e cache=90). Il refresh mantiene il contratto per cui, dopo la chiamata, l'entità in sessione riflette la scrittura — **è usato davvero**, non è cosmetico.
    >
    > **Non aggiungere `populate_existing=True`**: invalida le relazioni già caricate sull'istanza e in async diventa `MissingGreenlet` (provato e ritirato). Mai `session.expire` (stesso motivo).
    >
    > **Attenzione al `refresh` su un attributo con una modifica pendente**: la butta via (`autoflush=False`, quindi la modifica non è ancora andata al DB). Preso da un test unitario esistente su `grant_xp`. Se scrivi in SQL invece di mutare l'istanza il problema non esiste — non resta mai niente di pendente.
    >
    > **I lock restano dove servono davvero**, cioè dove SQL da solo non basta: (a) `transfer` locka i due wallet in ordine di **`tg_id` crescente**, perché due righe toccate insieme possono andare in deadlock; (b) `lock_balance` per l'unica operazione che ha bisogno del valore corrente (`admin_service.set_balance`: un target assoluto non è aritmetica relativa); (c) il ramo `capped` di `grant_xp`, perché un cap è un min/max contro un valore memorizzato e non ha una scrittura portabile fra Postgres e SQLite. Ordine di lock canonico **Event → User → Wallet**; il ramo *uncapped* di `grant_xp` non prende lock **apposta** (invertirebbe l'ordine su cui si appoggia `resolve_event`), per questo la sua aritmetica deve essere sicura da sola.
    >
    > **Ultimi due siti della stessa forma, chiusi.** `xp_service.airdrop_xp` era il read-modify-write più largo del bot — leggeva tutti gli utenti e riscriveva totali assoluti, quindi ogni XP concesso nel frattempo (un quiz che chiude, una scommessa che si risolve) spariva senza traccia; ora è **un solo `UPDATE` relativo**, col tier ricalcolato da una select **per colonna** e raggruppato per tier di destinazione (una manciata di statement, non uno per utente). `quiz_service.reset_quiz` leggeva lo stato da una **entità** sotto `FOR UPDATE` e ora lo legge come **colonna** sotto lock; le sue scritture restano mutazioni ORM **apposta**, perché assegnano solo costanti (mai delta) e sono quindi corrette anche su un'istanza stale — è ciò che permette a `cb_reset` di ri-renderizzare il dettaglio senza ricaricare. Di conseguenza **`get_quiz` non ha più `for_update`**: era senza chiamanti, e lasciarlo disponibile invitava a rifare esattamente questo errore.
    >
    > **Queste due si misurano senza Postgres.** Una scrittura SQL emessa nella stessa sessione è invisibile alla identity map **esattamente quanto** il commit di un'altra transazione: `update(...).values(xp=User.xp + 500).execution_options(synchronize_session=False)` rende l'istanza in memoria bugiarda, e la gara si riproduce con una sessione sola. Vale per ogni difetto la cui causa è la **cache stale** (non per i lost update veri, che restano appannaggio di `TEST_PG_URL`). Utile quando Docker non c'è.
23. **Moderazione**: `EXTERNAL_MODERATION=true` blocca tutte le mutazioni disciplinari avviate dall’istanza, prima di target/FSM, incluse callback obsolete e revoche. La sync nativa resta attiva (§18). Ogni azione abilitata (comando o dashboard) passa dal guard **self/bot-target** (`admin._guard_mod_target` / `admin_dashboard._mod_guard`, basato su `message.bot.id`, niente `get_me()`).
24. **Backup/export** (§25): tutto in **streaming** (mai un dataset intero in RAM — il bot è cappato a 300 MB), scritture **atomiche** (`utils.atomic_io`: tmp+fsync+replace; archivio chat = membri gzip concatenati con manifest + recovery-truncate). Il `backup_loop` e i comandi non devono **mai** bloccare l'event loop né far crashare il bot (loop in `try/except` totale). L'archivio chat è **opt-in** (creds Telethon assenti ⇒ disattivo); la cronologia si legge **solo** via MTProto/Telethon (la Bot API non può). La `TELEGRAM_SESSION` è una credenziale sensibile: solo `.env`, mai committata.
25. **Nuovi tipi-evento solo via registro** (`handlers/event_types`, §18.2): si implementa una spec `EventType` e la si registra in `register_builtin()`. **Vietato** ramificare per tipo in `cb_start_now`/`cb_close`/`cb_type`/`execute_task` o reintrodurre dict tipo→handler (`_TYPE_LABEL`/`_RENDER`). Le spec **non committano** (§5): committa il chiamante.
    > Verificato sul campo: Guess The Game e Sound Quest sono entrati **senza toccare né `events.py` né `schedule.py`** — una spec parametrizzata (`GuessType(kind=…)`) e due righe in `register_builtin`. Quando due tipi differiscono solo per etichette e per un media, si **parametrizza la spec** invece di scriverne due: sono percorsi che pagano monete, e due copie sono due posti dove correggere lo stesso bug.
26. **Trofei & Locanda** (§11/§12): nuove **condizioni trofeo** si aggiungono al **dispatch** di `check_and_award_milestones` + a `TROPHY_CONDITIONS` + a `describe_condition` (mai catene `if/elif` fuori dagli helper). Le condizioni scoped usano **`Badge.condition_param`** (key item/categoria/gioco o slug `;`-separati per `collection`); colonna nuova ⇒ voce in `_MIGRATIONS`. Le **`collection`** si risolvono a **punto fisso** (sblocco a catena nello stesso commit). **Chiavi disgiunte**: consumabili `cons_*`, cosmetici `tag_*` (namespace `shop_purchases.item_key` condiviso). Acquisto consumabile: **flush prima** del milestone check (autoflush off). Cataloghi (consumabili/categorie/trofei) **solo via CSV + default Python**, mai hardcode negli handler. Nuovi giochi col podio chiamano `progress_service.record_podium(game_key, rank)` — i loro trofei `podium_count`/`first_place_count` si attivano da soli.
27. **Chiamate LLM che decidono qualcosa** (§19.b) non passano da `generate_completion`: quella è tarata sull'intrattenimento (temperature 0.9, testo libero). Un giudizio usa `ai_service.judge_equivalence` — temperature 0, schema `strict`, e un parse che **ammette solo l'enum `correct|series|wrong`**. Solo `correct` può vincere; `series` è un indizio. Non esiste un «forse»: un raise significa *non dimostrato corretto*, mai *corretto*. L'output testuale del modello **non raggiunge mai un utente**.

---

## 23. Test suite

### Struttura

```
tests/
├── conftest.py               # Engine in-memory SQLite + fixture condivise
├── unit/
│   ├── test_config.py        # Settings parsing (admin_ids validator)
│   ├── test_exceptions.py    # Eccezioni custom (attributi + messaggi)
│   ├── test_keyboards.py     # Keyboard builder (testi, callback data, URL)
│   ├── test_rate_limit.py    # RateLimitMiddleware (finestre, isolamento utenti)
│   ├── test_payout.py        # compute_payout_preview (funzione pura)
│   ├── test_xp_service.py    # rank_for_xp + tetto giornaliero + set/airdrop (funzioni pure/async)
│   ├── test_catalog_loader.py # parse CSV trofei/ranghi/cosmetici/consumabili/categorie + condition_param + fallback + righe malformate
│   ├── test_locanda_catalog.py # helper consumabili (sync) + describe_condition (item/category/podio/collection)
│   ├── test_group_guard.py   # invalidate_cache, _chat_type, _NON_MEMBER_STATUSES
│   ├── test_ai_service.py    # Groq client (aioresponses): success/timeout/http/malformed/no-key
│   ├── test_moderation_service.py # parse_duration + mappatura errori (Bot fake)
│   ├── test_admin_filter.py  # is_admin (admin_ids, cache TG mockata, fail-closed)
│   ├── test_ai_cooldown.py   # _check_cooldown (esenzione admin, finestra, check non consuma)
│   ├── test_schedule_parse.py # parse_run_at + parse_duration (assoluto/relativo/passato/invalid/cap 365gg)
│   ├── test_error_handler.py  # dp.errors: log con contesto, alert callback, rumore benigno silenziato
│   ├── test_quiz_prizes.py   # consolation_amounts / participation_floor (funzioni pure)
│   ├── test_keyboards.py     # keyboard builder (incl. shop cosmetici: affordable/owned/callback)
│   ├── test_text_utils.py    # utils.text.esc (escaping HTML, None, troncatura) + chunk_blocks (split ≤4096)
│   ├── test_fun_ai_hardening.py # clip_source / output parse_mode=None + wrapper CONTENUTO
│   ├── test_atomic_io.py       # scrittura atomica, sha256, troncatura, append membri gzip + rollback
│   ├── test_backup_loop.py     # due-ness, pre-flight non scrivibile, il loop sopravvive a un tick rotto
│   ├── test_scheduler_loop.py  # _run_due_task (rollback prima di mark_failed, skip≠errore), il loop non muore
│   ├── test_router_order.py    # ROUTERS: ogni modulo con un router è registrato, admin_betting<betting, common ultimo
│   ├── test_chat_archive.py    # build_record/classify_media, _archive_range (dedup/append/no-op), _recover
│   └── test_admin_dashboard_kb.py # tastiere dashboard (grammatica callback, paginazione)
└── integration/
    ├── test_economy_service.py  # credit / debit / transfer / daily / history
    ├── test_economy_locking.py  # validazione amount>0 (credit/debit) + daily idempotente
    ├── test_badge_service.py    # sync_trophies / award / milestones (rarità, default catalog)
    ├── test_trophies.py         # condizione xp / item_purchases / category_purchases / shop_purchases / podium / collection (punto fisso) / sync upsert / leaderboard_trophies
    ├── test_xp_admin.py         # grant/set/airdrop XP + parità audit (xp_grant/xp_set/xp_airdrop) + leaderboard_xp
    ├── test_bet_service.py      # create_event / place_bet / resolve / cancel
    ├── test_bet_locking.py      # no bet su evento locked + total_wagered atomico
    ├── test_group_registry.py   # id gruppo effettivo: fallback / override / migrazione persistita / restart
    ├── test_shop_service.py     # cosmetici: acquisto debita + applica tag, idempotenza, niente mute
    ├── test_db_middleware.py    # _upsert_user (upsert, update, idempotenza)
    ├── test_admin_service.py    # set_balance / mass_credit / warn / dossier / stats / audit / list_users
    ├── test_consumable_service.py # consumabili: record_consumption ripetibile, purchase_counts, inventory, category_total
    ├── test_progress_service.py  # record_podium / podium_counts (podi + primi posti, aggregato "any")
    ├── test_quiz_service.py     # create/add_question / record_answer / podium / award_prizes (legacy + per-rango + consolazione)
    ├── test_admin_dashboard.py  # apply_warning (audit + escalation) / render_user_detail / user picker
    ├── test_schedule_service.py # schedule / due_tasks / mark_done|failed / cancel
    ├── test_state_roundtrip.py  # export_state → import_state: valori preservati, DB non vuoto rifiutato, checksum
    ├── test_migrations_pg.py    # [pg] _MIGRATIONS: schema fresco, idempotenza, guardia dialetto,
    │                            #   colonne ri-aggiunte da un deploy vecchio, BIGINT >2^31, indici ledger
    ├── test_scheduler_failure_path.py # path di errore su sessione reale: esiti/notifiche con primitivi dopo il rollback
    ├── test_scheduler_batch_isolation.py # batch su SQLite/PG: sessioni indipendenti, retry/skip/hook, task cancellati/spostati
    └── test_money_concurrency_pg.py # [pg] gare su denaro/XP/bet/quiz — 16 guardie di regressione
```

### I test marcati `pg` (PostgreSQL reale)

Servono perché due cose sono **strutturalmente invisibili** alla suite SQLite, ed entrambe stanno sul
path denaro: `SELECT ... FOR UPDATE` è un no-op su SQLite, e il suo engine in-memory usa `StaticPool`,
che dà a ogni sessione la **stessa connessione** — quindi la stessa transazione: una gara a due
sessioni non è scrivibile lì. In più `run_migrations()` esce subito se il dialetto non è postgresql,
quindi `_MIGRATIONS` (che gira in **produzione a ogni deploy**) non era mai stato eseguito da un test.

Fixture in `conftest.py`: `pg_engine` (schema fresco per test) → `pg_sessions` (la **factory**, perché
questi test aprono due sessioni indipendenti) → `pg_session`, `pg_user_factory`. Le fixture SQLite
esistenti sono intatte: senza `TEST_PG_URL` i test `pg` **skippano**, quindi il run locale di default
non richiede Docker.

⚠️ **`pg_engine` fa `drop_all`** e rifiuta ogni URL il cui nome DB non finisce in `_test`: quello del
compose si chiama `gamingbot`, a un carattere di distanza. La guardia non è decorativa.

```bash
docker run -d --name gcb-pg-test -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=postgres \
  -e POSTGRES_DB=gamingbot_test -p 5433:5432 postgres:16-alpine
export TEST_PG_URL="postgresql+asyncpg://postgres:postgres@localhost:5433/gamingbot_test"
pytest -m pg -rxX          # -rxX elenca xfail E xpass
pytest -m "not pg"         # esplicitamente senza
```

Questi test sono nati `xfail(strict=True)` come strumento diagnostico: ognuno provava che un sito era
rotto, e `strict` faceva fallire la build su un xpass — cioè "questo sito è già sicuro". Sono stati
tolti uno per commit man mano che i siti venivano corretti. **Oggi sono tutti guardie di regressione
e non c'è più nessun xfail**: se uno torna rosso, qualcuno ha rimesso una decisione sul denaro in
Python. Vedi regola 22 per il meccanismo e il pattern corretto.

### Eseguire i test

```bash
pip install -r requirements-dev.txt
pytest                                       # tutti i test (src-layout: pythonpath=src in pyproject)
pytest --cov=src --cov-report=term-missing  # con coverage
pytest tests/unit/                           # solo unit
pytest tests/integration/                   # solo integration
```

### Env vars richieste

Set automaticamente in `tests/conftest.py` con `os.environ.setdefault`.
In CI vanno passate come `env:` nello step pytest (vedi `.github/workflows/tests.yml`):

```
BOT_TOKEN=1234567890:AAFtesttoken_ci
DAILY_REWARD_COINS=100
DB_URL=sqlite+aiosqlite:///:memory:
```

### Fixture principali

| Fixture | Scope | Descrizione |
| --- | --- | --- |
| `engine` | function | SQLite in-memory, tabelle create, dispose al termine |
| `session` | function | `AsyncSession` legato all'engine del test |
| `user_factory` | function | Factory `async (tg_id, coins=0, **user_kwargs) → (User, Wallet)` (accetta `xp=`, `xp_today=`, …) |
| `seeded_session` | function | Come `session` + catalogo trofei pre-popolato (`seed_badges` → `sync_trophies`) |

### Coverage attuale

Misurati, non stimati (`pytest --cov=src`, con Postgres). Il range è per-file, l'aggregato
è per package — un package può avere un aggregato alto e un file molto peggio, che è
esattamente com'era nascosto `services/backup/loop.py` a 0% sotto un «`services/*` 96-100%».

| Package | Range per-file | Aggregato |
| --- | --- | --- |
| `config_data/*` | 100% | 100% |
| `exceptions/*` | 100% | 100% |
| `database/*` | 88–100% | 99% |
| `filters/*` | 98–100% | 97% |
| `services/*` | 64–100% | 91% |
| `utils/*` | 88–100% | 91% |
| `keyboards/*` | 44–100% | 77% |
| `middlewares/*` | 39–100% | 73% |
| `handlers/*` | 21–100% | 38% — richiedono mock del framework aiogram, testati E2E con Docker |

I due peggiori sono `middlewares/db_middleware.py` e `handlers/_targeting.py`: entrambi
stanno su ogni update o su ogni comando che prende un bersaglio, quindi sono i prossimi
candidati sensati, non i file grandi con l'aggregato basso.

### Note implementative

- **identity map SQLAlchemy**: non pre-caricare `user_bets` con `selectinload` nel fixture `_create_event` — segnerebbe la collezione come "loaded" (vuota). **La stessa trappola era un bug di produzione**: `resolve_event` leggeva i bet da `event.user_bets`, e chi teneva l'evento teneva anche quella collection — una scommessa piazzata dopo lo snapshot veniva addebitata e mai liquidata. Ora li rilegge con una query. Vedi regola 22.
- **un `refresh` butta via una modifica pendente sullo stesso attributo** (`autoflush=False` ⇒ la modifica non è ancora nel DB). Motivo in più per scrivere in SQL invece di mutare l'istanza: così non resta mai niente di pendente. Fissato dalla guardia «due grant nella stessa transazione» in `TestUncappedXp`.
- **la identity map usa riferimenti deboli** — un oggetto caricato e non conservato viene garbage-collected e sparisce dalla mappa. È il motivo per cui `_upsert_user` non avvelena la sessione, e va tenuto presente prima di "ottimizzare" mettendo lo `User` in `data`: lo renderebbe **forte**, e ogni lock di ogni servizio diventerebbe vulnerabile su tutti i ~190 handler. Il tripwire è `TestMiddlewareDoesNotPoisonTheSession`.
- **due sessioni sullo stesso DB non sono esprimibili su SQLite in-memory**: `StaticPool` dà a ogni sessione la **stessa** connessione, quindi la stessa transazione. Ogni test di concorrenza reale richiede il fixture `pg_engine` (marker `pg`).
- **timestamp SQLite**: `func.now()` ha precisione al secondo → ordinamento `get_history` usa `(created_at DESC, id DESC)` come secondary sort.
- **`create_all` e `_MIGRATIONS` producono DDL diverse**: le colonne con `default=…` nei modelli non hanno default *server-side* su uno schema nuovo (SQLAlchemy lo applica in Python), mentre `_MIGRATIONS` le ricrea come `NOT NULL DEFAULT …`. Irrilevante via ORM, rilevante per un `INSERT` SQL grezzo. Fissato in `tests/integration/test_migrations_pg.py`.

### GitHub Actions (CI/CD)

Tre workflow in `.github/workflows/`:

- **`tests.yml`** — push + PR su qualsiasi branch; `pytest --cov=src -rxX` → `ruff check src/` →
  `mypy` (§1); opzionale Codecov (`CODECOV_TOKEN` nei secrets). È anche `workflow_call`
  (riusabile come gate). Include un **service `postgres:16-alpine`** (DB `gamingbot_test`) e
  passa `TEST_PG_URL`, che abilita i test marcati `pg`; `DB_URL` **resta SQLite**, perché
  `database.connection` costruisce il suo engine all'import e non deve puntare al DB di test.
  `-rxX` elenca xfail e **xpass**: serviva quando le gare sul denaro erano `xfail(strict=True)`
  (un PASS inatteso faceva fallire la build). Oggi non ci sono più xfail; il flag resta perché
  è così che si vede subito se qualcuno ne reintroduce uno.
  Coverage con ratchet **`fail_under = 59`** in `pyproject.toml`: si alza, non si abbassa.
- **`docker-image.yml`** — push su `main`/`test` o di un git tag `v*.*.*`: job `test`
  (chiama `tests.yml`) → `build-and-push` su **GHCR** (`ghcr.io/${{ github.repository }}`). L'immagine
  si pubblica **solo se i test passano**. Build **multi-arch** `linux/amd64,linux/arm64` (via
  `setup-qemu-action` + `platforms:` su `build-push-action`); cache `gha`, `packages: write`;
  `concurrency` per-ref (un push supera il precedente sullo stesso branch).
  **Modello di release a due branch (versioning):**
  - **`test`** (staging) ⇒ ogni tag col suffisso **`-test`**: `latest-test` (rolling) + `sha-<short>-test` (pinned).
  - **`main`** (prod) ⇒ ogni merge pubblica `latest` (rolling) + `sha-<short>` (pinned), **senza** suffisso.
  - **git tag `vX.Y.Z`** (su un commit di main) ⇒ release **immutabile** semver: `X.Y.Z` + `X.Y` + `X`.
  `latest` segue **sempre** la HEAD di main; i numeri di versione sono snapshot immutabili. Il suffisso
  `-test` è applicato via `flavor: suffix=…,onlatest=true` condizionato a `github.ref`; i tag per-branch
  sono gated da `enable=${{ github.ref == … }}`; i tag semver da `type=semver` (solo su ref tag).
  **Tagliare una release:** merge su `main` → `git tag v1.2.3 && git push origin v1.2.3`.
  *Niente filtro `paths`*: ogni push a un branch di release pubblica (così "ogni merge su main rilascia"),
  la build cache rende economiche le ricostruzioni ed evita il footgun "tags + paths".
- **`compose-artifact.yml`** — push che tocca `docker-compose.yml`: valida (`docker compose config`)
  e pubblica `docker-compose.yml` + `.env.example` come **artifact** (nessuna immagine).

Regola: **push su `main`/`test` o tag `v*` ⇒ immagine GHCR** (gated dai test, suffisso/versione per ref) ·
**compose cambia ⇒ solo artifact** · **ogni push ⇒ i test girano**.

### Watchtower: rischio noto e accettato

`containrrr/watchtower` è **senza tag** (quindi `:latest`), l'immagine upstream non è più
manutenuta (da lì la env var che forza la versione dell'API Docker: quella immagine manda
la 1.25, rifiutata dai daemon moderni) e monta `/var/run/docker.sock` in **lettura e
scrittura**, che sull'host equivale a root. Cioè: la cosa che aggiorna il bot da sola non è
fissata a un digest e ha le chiavi di casa. Con quel socket, `docker inspect` espone anche
`BOT_TOKEN`, `GROQ_API_KEY`, la password Postgres e `TELEGRAM_SESSION` — quest'ultima è una
credenziale di account **completo**, non del bot.

**Consapevole, e si tiene così.** Le alternative sono state guardate e scartate: fissare un
digest, passare a un fork mantenuto, mettere davanti un socket-proxy, o togliere Watchtower
e fare il pull da GitHub Actions via SSH. Ognuna costa setup e la più pulita costa
l'auto-update. Non riaprire la discussione senza un fatto nuovo (una CVE su quell'immagine,
o il registry che smette di servirla).

---

## 24. Checklist prima di ogni PR

- [ ] `pytest` passa (540+ test verdi)
- [ ] `python src/main.py` importa senza errori (o `PYTHONPATH=src python -c "import main"`)
- [ ] Tutti i nuovi handler usano `db_session: AsyncSession`
- [ ] Service non committano (salvo eccezioni documentate)
- [ ] Nuovi deep-link registrati in `common.cmd_start`
- [ ] Nuovi comandi **utente** aggiunti a `_PRIVATE_COMMANDS` / `_GROUP_COMMANDS`; comandi **admin** solo in `/help`
- [ ] **Stringhe user-controlled** in messaggi HTML passate da `utils.text.esc` (regola 20)
- [ ] **Nessun `settings.group_id` a runtime** — `group_registry.get_group_id()` (regola 21)
- [ ] Mutazioni denaro/XP/bet decise **in SQL**: check nella `WHERE`, aritmetica nella `SET`, `synchronize_session=False` + `refresh`. Letture per colonna, non per entità. Lock solo dove SQL non basta (ordine Event→User→Wallet, wallet per `tg_id` crescente); `credit/debit` con `amount>0` (regola 22)
- [ ] Trofei conditions aggiornate se aggiunte nuove metriche su `User`; nuove colonne `User` ⇒ voce in `_MIGRATIONS` (anche cambi di **tipo** colonna)
- [ ] `User.xp` mutato solo via `xp_service`; nuove sorgenti XP classificate capped/uncapped
- [ ] Nuovi cosmetici/consumabili/categorie/trofei/ranghi: aggiungere al CSV (`catalogs/*.example.csv` + default Python), non hardcodare nel codice; nuove condizioni trofeo via dispatch + `TROPHY_CONDITIONS` + `describe_condition` (mai `if/elif` sparsi); `collection` a punto fisso
- [ ] Nuovi service method coperti da integration test
- [ ] Azioni admin mutanti loggate via `log_action` + guard self/bot-target; nuovi comandi AI con cap di lunghezza, input clippato, output `parse_mode=None`, nessun filtro moderazione nel payload
- [ ] Nuovi check admin via `is_admin`; nuovi **tipi-evento** via spec `EventType` registrata in `register_builtin` (mai `if/elif` in hub/scheduler, §18.2/regola 25); quiz: handler `poll_answer` registrato
- [ ] **Backup/export** (§25): nuove tabelle ⇒ entrano automaticamente nell'export (`Base.metadata.sorted_tables`), eccetto le due tabelle private di moderazione; IO file solo via `utils.atomic_io`; nessuna nuova lettura non-streaming su tabelle grandi; archivio chat resta opt-in e non bloccante

---

## 25. Backup & esportazione stato

Due sottosistemi **opt-in, non bloccanti, additivi** (se non configurati restano inerti).
**File:** `utils/atomic_io.py` (primitive crash-safe), `services/backup/{state_export,chat_archive,loop}.py`,
`handlers/backup.py`, `scripts/{export_state,import_state,login_telethon}.py`.

**Principi (host a 300 MB):** streaming end-to-end (cursore server-side / iterazione messaggio-per-messaggio,
nessun dataset in RAM); scritture **atomiche** (`atomic_write_bytes`: tmp→fsync→`os.replace`); loop di
background in `try/except` totale (come `scheduler_loop`); compressione gzip streaming; un `asyncio.Lock`
serializza i run sull'archivio chat.

### 25.1 Esportazione stato (`state_export`)

Dump **logico engine-agnostico** (SQLite↔Postgres) delle tabelle esportabili (`Base.metadata.sorted_tables`,
ordine FK-safe) in **JSONL gzip**: header (`schema_version`, `created_at`, dialect, conteggi) + una riga
`{"t","r"}` per riga DB. Solo `datetime/date` hanno (de)serializzazione speciale; tutto il resto è
JSON-native. Snapshot pubblicati **atomicamente** + ruotati (`backup_state_keep`) + `state-latest.jsonl.gz`
(hardlink, swap atomico) + sidecar `.sha256`. `import_state(session, src, mode)`: verifica sha256 + schema,
`mode="empty"` (rifiuta DB non vuoto, caso migrazione) o `mode="replace"` (svuota, distruttivo). **No-commit**
(§5): il caller (CLI/handler) committa. Le nuove tabelle entrano automaticamente salvo `moderation_cases` e
`moderation_reports`, escluse anche da header e import. Il restore replace
è bloccato in presenza di pratiche private.

### 25.2 Archivio chat (`chat_archive`, MTProto/Telethon)

La **Bot API non legge la cronologia** → si usa una sessione **utente** Telethon (`StringSession`, credenziale
sensibile, `scripts/login_telethon.py`). **Un solo** file `chat-archive.jsonl.gz` = sequenza di **membri gzip
concatenati** (uno per range) + `chat-archive.manifest.json` (`committed_offset`, `last_message_id`,
`anchor_ts`, `sha256`). **Prima esecuzione**: tutto fino ad `anchor_ts` (= ora del primo backup); **successive**:
solo i messaggi dopo `last_message_id` fino al nuovo cutoff → file che cresce per range. **Recovery**: se un
crash lascia un membro parziale, il run successivo tronca a `committed_offset` (mai rotto). **Foto/audio/media
non scaricati** (solo label `media` + caption). Client **connect-on-demand → disconnect** a fine run (nessuna
2ª connessione persistente). Il core puro (`build_record`/`classify_media`/`_archive_range`/`_recover`) è
Telethon-agnostico e unit-testato con fake.

### 25.3 Loop & comandi

`services/backup/loop.backup_loop()` avviato in `main()` (accanto a `scheduler_loop`): valuta la due-ness dagli
artefatti su disco (mtime snapshot / `updated_at` manifest), esegue `export_state` e/o `run_chat_backup` quando
dovuti. `/backup` (archivio chat) e `/esporta` (stato) — admin, redirect-to-private, DM del file se ≤ 50 MB,
audit `log_action`; deep-link `backup`/`esporta` in `common.cmd_start`. Restore = **solo CLI**
(`scripts/import_state.py`), mai bottone Telegram distruttivo.

> `tests/unit/test_backup_loop.py` (il modulo era a **0%**, ora 100%). Le garanzie coperte sono
> quelle che tengono in piedi il bot, non i dettagli: la soglia di due-ness è `>=` e non `>` (con
> `>` una cadenza giornaliera slitta sempre più tardi); il pre-flight salta il giro con **un**
> warning invece di un traceback EACCES a ogni scrittura; entrambi i backup sono avvolti in un
> `except` largo, quindi uno rotto non ferma l'altro; il loop sopravvive a un tick che solleva.
>
> Verificate **per mutazione**, non per coverage: 5 modifiche introdotte a mano nel modulo, una
> per garanzia, e ognuna fa fallire il test corrispondente. È così che ho scoperto che la mia
> prima asserzione sul confine `>=` non pinnava niente — `now - 24h` è già 24.000001 ore quando
> il confronto gira, quindi passava in entrambi i casi.

### 25.4 Permessi di scrittura (Docker)

`/app/backups` è un **named volume `bot_backups`**, *non* un bind mount `./backups`: alla prima creazione
il volume eredita l'ownership della dir nell'immagine (`botuser`, UID 1001, vedi `Dockerfile`), così il
processo non-root **scrive sempre** — un bind mount sarebbe di proprietà dell'host → `EACCES`. Difese nel
codice: `atomic_io.probe_writable(dir)` (pre-flight `write+unlink`, mai solleva) chiamato all'avvio
(`main`, warning non bloccante) e a ogni tick (`backup/loop`, salta il giro con un warning chiaro invece di
uno stack trace `EACCES`); `atomic_write_bytes`/`GzipMemberWriter.open` loggano il path su `OSError`. I
backup si recuperano via DM `/backup`·/`esporta` o `docker cp`.

---

## 26. Alert al maintainer (`utils/alerts.py`)

Ogni `log.warning`/`log.error`/`log.exception` a livello ≥ `ALERT_MIN_LEVEL` arriva in
**DM privato** a ogni id di `ADMIN_IDS` — non solo quello emesso da `src/`. Non c'è niente
da chiamare: è un `logging.Handler` agganciato alla **radice** dei logger di Python
(`logging.getLogger()`, non un logger nominato) in `main()`, quindi un modulo nuovo che
logga un guasto è già coperto, e con lui qualunque libreria di terze parti che usi
`logging`. Non è un effetto collaterale, è il pezzo migliore del design: è così che il
canale cattura anche `aiogram.event`, cioè i guasti nei middleware esterni che `dp.errors`
non vede mai — senza la radice resterebbero invisibili. Un admin che riceve un
`[ERROR] aiogram.event` non sta ricevendo un alert rotto: sta ricevendo esattamente il
guasto che questo canale esiste per mostrare.

**Polling e fallback recuperabili:** un filtro sul logger `aiogram.dispatcher`
lascia invariati i log ma esclude dai DM il messaggio di backoff e i soli
`TelegramNetworkError` nei primi 60 s di una sequenza. Il log INFO di connessione
ripristinata azzera la finestra; autenticazione, conflitti e altri errori restano
immediati. Il router AI testuale registra i tentativi falliti a INFO e avvisa a
WARNING se nessun provider risponde. Il breaker dura 900 s per 400/401/403/404,
60 s per gli altri guasti. Cancellazioni e difetti di programmazione propagano.

**Le tre regole che lo tengono in piedi:**

1. **`emit()` non fa I/O.** Bufferizza e basta. Il logging è sincrono e viene chiamato
   dentro gli handler: un invio lì bloccherebbe l'event loop a ogni riga di log.
2. **Il sender non logga mai.** Un errore di consegna che finisse nel logger rientrerebbe
   nel buffer e il bot si alimenterebbe alert all'infinito. Le consegne fallite si
   **contano** e si riportano col drain successivo.
3. **Le ripetizioni si deduplicano per template + tipo di eccezione**, non per messaggio
   formattato: «Annuncio round %s fallito» è un guasto solo, che riguardi il round 7 o l'8.
   Il tipo di eccezione entra nella chiave per distinguere errori diversi dei logger
   catch-all. `handlers.errors` e `middlewares.group_context` inseriscono la classe nel
   template, così la deduplicazione funziona anche senza `exc_info` sensibile. Altri log
   e le librerie esterne possono ancora includere contenuti o traceback. Finestra 300 s,
   e le soppresse si riportano.

**Limiti accettati, non difetti aperti:** N admin = N messaggi; riceve solo chi ha già
avviato il bot in privato (lo stesso limite di `main.py`, dove i comandi admin si
registrano best-effort); gli admin Telegram del gruppo che `is_admin` riconosce **non**
ricevono, perché la sorgente è `settings.admin_ids`; nessuna persistenza e nessun ack;
il canale vive nel processo del bot, quindi un guasto che ne impedisce l'avvio — o che
lo uccide — non produce nessun alert: non c'è un processo rimasto in piedi che possa
drenare il buffer.

**Formato `parse_mode=None`**: un traceback non è HTML, e un `esc` dimenticato
trasformerebbe l'alert su un bug in un bug. Stessa scelta dei comandi AI (§17).

---

## 27. Inline eventi & giochi AI persistenti

### Telefono senza fili (rollout test, opt-in)

`telephone` è un tipo-evento registrato, senza ramificazioni in hub/scheduler.
Condivide `AIGameSession` e il ledger `AIGameTurn`; le nuove tabelle
`TelephoneGame` (snapshot modello/provider/prezzo massimo) e `TelephoneVisit`
(esposizione, token, prompt DM e descrizione) nascono da `metadata.create_all`.
`telephone_games.stage_attempts` viene aggiunto con DDL idempotente in
`_MIGRATIONS` anche sulle istanze già rilasciate. Nessun premio CoInn/XP.

Una sola staffetta running per gruppo (advisory lock PostgreSQL all'avvio), quattro
partecipanti distinti, massimo quattro immagini e 30 minuti complessivi. Deep-link
`telefono_<id>` → verifica membership fail-closed → claim SQL condizionale → commit
→ consegna privata protetta → armo i 120 secondi per scrivere. Il lease di consegna
è separato (30 secondi). Chi ha prenotato/può aver visto non rientra nella catena,
anche dopo un abbandono. Nessun roster obbligatorio: la staffetta torna libera.

Le descrizioni (1–150 caratteri) arrivano solo come reply al prompt DM persistito,
con identità e token validi e nessun altro FSM attivo; comandi e altri reply non
vengono intercettati. `begin_generation` fa CAS prima della rete: un duplicato
non genera. Il provider riceve **solo l'ultima descrizione + stile fisso**, senza
chat, cronologia, prompt iniziale o immagini precedenti. `image_service` usa Image
API OpenRouter async, provider pinned, `n=1`, PNG 1K e controllo listino fresco
che rifiuta unità sconosciute. Lo stile è cinematografico/fotorealistico, salvo altro
mezzo visivo esplicito nella scena; non forza più il fumetto. Richiede dettagli visivi senza aggiungere
protagonisti o trame alla descrizione; nessun LLM intermedio. Solo per FLUX 3 Image
Klein / Black Forest Labs, `steps=16` viene passato nelle opzioni provider se il
discovery fresco pubblicizza `steps` e lo slug atteso. Nessun override generico,
nessun aumento di risoluzione/cap e nessuna attesa artificiale: il timeout non è
un controllo qualità. Lo schema `ImageGenerationProviderPreferences`
non espone `max_price`: non inviare il campo del router testuale fingendo che sia
un vincolo immagini. Il tetto è un gate di preflight con margine; un cambio prezzo
tra GET e POST resta un limite dichiarato. Per un hard cap esterno usare il limite
mensile sulla key OpenRouter, non alzarlo automaticamente per le immagini.
`ai_budget.reserve_cost` prenota il tetto immagine nella lane `openrouter_other`
e nel cap globale già esistenti, senza aumenti. Costo assente/timeout = addebito
conservativo del tetto; nessun retry automatico del POST pagato. Ledger senza prompt.

I task `expire` interni rilasciano writer e pause scadute e chiudono generazioni
orfane dopo 240 secondi (timeout provider fino a 120s, più margine rete/Telegram).
Un errore transitorio gestito (timeout/rete/429/5xx) preserva la catena in pausa
per 120s: il titolare può confermare **un solo** nuovo tentativo o lasciare il
passaggio. `stage_attempts` ammette massimo due job per tappa, condivisi fra tutti
i partecipanti; si azzera soltanto dopo il completamento. Retry manuale = nuovo
token CAS, quindi doppio click e completamenti tardivi non generano/scrivono due
volte. Nessun retry pagato automatico, neppure dopo restart. Al secondo errore o
su errore permanente si rivela il prefisso raccolto. Il cap mensile non aumenta.
Un rifiuto della richiesta (400/422 non attribuito alla route, o moderazione
identificata) riapre invece `writing` per al massimo 120s sul prompt già consegnato.
Il SQL verifica la nuova descrizione e usa lo stesso tetto di due job per tappa:
la stessa descrizione e i vecchi bottoni retry non possono riavviare il POST.
La sola diagnostica classifica un corpo errore limitato a 16 KiB e 1s; nei log
entra solo una categoria fissa. Il rifiuto della route resta permanente.
Una generazione ammessa prima della deadline può terminare; poi si chiude.
I log riportano stage/kind/status HTTP, durata e request-id tecnico, mai prompt,
corpi di errore, credenziali o descrizioni.
Una card gruppo viene editata per progresso e finale fisso (nessun album),
con una notifica best-effort prenotata una volta nel DB. Da due a quattro tappe
mostra gli originali prima/dopo affiancati senza crop e la descrizione iniziale.
`telephone_games.comparison_file_id` è additivo: NULL prima del tentativo, stringa
vuota dopo la prenotazione, `file_id` dopo l'upload. Il CAS precede download e
composizione locale (massimo 4 MiB e 4 MP per foto); sono conservati solo ID
Telegram, non file. Su errore o interruzione resta la via con ultima foto:
l'admin può riaggiornare la card senza ripetere la composizione. Una tappa =
foto singola, zero tappe = testo.

**Com’è successo?** apre `/start telr_<id>` dopo onboarding e prima di
`leave_answering`. Richiede partita conclusa e pubblicata nel gruppo effettivo,
DM del lettore e membership verificata anche ai tap successivi. La navigazione
edita solo il messaggio privato, senza modifica FSM, annuncio o generazione.
Le vecchie callback `view`/`compare` verificano l'anchor e aprono lo stesso DM.
Ogni autore continua a ricevere in DM l'immagine della propria descrizione.
La primissima `send_message` conserva il consueto limite
Telegram send→salvataggio: un crash in quella finestra può lasciare una card orfana,
non una seconda generazione pagata. Il contenuto privato non è inviolabile agli
screenshot: `protect_content` riduce inoltri accidentali, non garantisce segretezza.

`TELEPHONE_ENABLED=false` per default: il rilascio del codice non abilita prod.
È un kill switch di visibilità e accesso, non solo di creazione: la capability
opzionale `enabled` della spec nasconde il tipo in `get`/`all_types` del registro,
quindi hub, programmazione, inline e contesto live AI non lo espongono.
`/immagine` sparisce dai menu Telegram e dal manuale/suggerimenti; `/eventi` non
menziona staffette. Reply, link, callback e pubblicazione delle card sono bloccati
anche per gli admin. Gli ingressi obsoleti mostrano al massimo un errore generico,
mai il nome della funzione. Le programmazioni disabilitate sono nascoste e, alla
scadenza, marcate done senza esecuzione, retry o notifica: non si accodano per una
futura riattivazione. Il dato storico rimane e nessun messaggio già inviato viene
cancellato. Il flag si configura nell'env dell'istanza e richiede un nuovo processo;
in Docker serve ricreare il container (`docker compose up -d --force-recreate bot`):
un semplice restart e Watchtower conservano l'env del container precedente.
Test `true`, produzione `false` o assente. Il codice resta identico nei branch.
`StartResult.audit_action/audit_detail` permette alla spec di richiedere audit:
il caller generico registra l'admin effettivo nella stessa transazione prima
del commit, senza indovinarlo dal creatore della partita.
Dettagli operativi e limiti: `docs/telephone-2026-11-12.md`.

### Altri giochi persistenti e inline

L'inline mode è esclusivamente una proiezione **read-only** di eventi aperti e
avvii futuri. `services.event_discovery` interroga soltanto le capability
opzionali `discover_open` / `describe_scheduled` dei tipi registrati: vietati
rami per tipo dentro l'handler inline. Le task con payload `close`/`lock` non sono
"coming soon". Il vecchio picker di utenti è storico e non va ripristinato.

La proiezione `PublicEvent.ends_at` aggiunge le scadenze senza confonderle con
nuovi avvii: la discovery associa il primo task pending `close`/`lock`/`expire`
alla coppia `(tipo, id)`, anche quando una chiusura è già scaduta, e mantiene
esclusi gli avvii passati. I sondaggi running partecipano a `discover_open`.
Il dossier live di Alduino include data/ora della community e scadenze locali.
La chat può usare il transcript ambientale solo sulla route OpenRouter ZDR;
`ALDUINO_PROVIDER=openrouter` la seleziona direttamente, sempre entro il cap
`OPENROUTER_OTHER_BUDGET_USD`. Gli adapter gratuiti mantengono il contesto del
ramo e i dati live, senza ricevere il transcript ambientale.

I giochi AI persistenti condividono `AIGameSession` (aggregate e lifecycle) e
`AIGameTurn` (ledger append-only), mentre ogni strategia possiede una tabella di
stato (`TwentyQuestionsGame`; in futuro misteri). Il tipo-evento `twentyq` pubblica
**Il gioco segreto di Alduino**; 20 Domande è il comportamento **legacy v1**.
La terminalizzazione è caller-owned: il caller committa, poi il publisher Telegram
agisce post-commit. Per l'avvio o un turno v2 registrato il publisher riceve l'ID
e legge la vista una sola volta sotto il lock di presentazione, prima dell'I/O
Telegram e a transazione chiusa al momento dell'invio. Un edit identico è un
successo: non ripubblica la card né cambia l'anchor. Avvio, chiusura e scadenza
sono ritentabili e la scadenza viene
ricontrollata dopo il lock, quindi un turno tardivo non entra nel ledger né paga premi.

Una sola sessione `twentyq` può essere avviata per gruppo: il service serializza
avvii manuali e programmati con advisory lock transazionale PostgreSQL sul gruppo,
poi controlla le sessioni running (v1 e v2). Non chiude né modifica eventuali
partite parallele preesistenti; `/aldusgame` ne segnala l'ambiguità senza sceglierne una.
`/aldusgame` mostra stato/quota e consente di giocare allo stesso modo a utenti
e admin, senza controllare il ruolo né aprire pannelli di gestione. Il comando distinto
`/gestisci_aldusgame` è admin-only e apre in privato la lista del tipo
`TwentyQuestionsType`, già usata da `/eventi`. Filtro admin sul comando e controllo
esplicito nel corpo per gli ingressi programmatici. Deep-link `manage_twentyq` con verifica
admin all'atterraggio; nessun dettaglio/segredo admin nel gruppo. La callback pubblica
`TwentyQuestionsStatusCb` («Vedi partita») è disgiunta dalle `EventCb` admin e mostra
solo DTO pubblici: identità del clicker esplicita, mai l'autore bot del messaggio.
In privato legge il gruppo effettivo senza pubblicare card o inviare turni; testo
dedicato invita a giocare nel gruppo. Con argomenti nel gruppo entrambi i ruoli
possono inviare domande o `RISPOSTA: titolo`, con gli stessi service/quote/deduplicazione
dei reply. La consultazione senza argomenti non chiama l'AI né consuma quote; l'eventuale
messaggio di riepilogo nel gruppo conserva soltanto la consueta mappatura reply.
Menu e manuale del gioco pubblici, gestione solo in menu/manuale admin; mutazioni di gestione sempre
dietro i filtri admin già presenti nell'hub.
I nomi canonici sono `/aldusgame` e `/gestisci_aldusgame`: i precedenti comandi
non sono alias. Restano invariati il deep-link `manage_twentyq`, le callback,
le chiavi persistite `twentyq` e le funzioni interne; nessuna migrazione dei dati.
Alias breve rimosso da router, menu e manuale. Le istruzioni comuni di card e help
invitano a rispondere al messaggio con una domanda o `Risposta: titolo del gioco`;
i reply a verdetti registrati rimangono comunque compatibili. Card, help senza partita
attiva e riepilogo personale terminano con `Digita /aldusgame per avere le informazioni aggiornate`.
Le scadenze visibili (anche nella conferma di creazione) usano `utils.daytime.to_local`,
con timezone community e DST, ma persistenza e confronti restano UTC naive.
Solo la presentazione dei premi è semplificata: avviso senza percentuali, minimi o
«Penalità sul pool» in help/card. Policy, proiezione e settlement non cambiano.
La spiegazione dei premi è condivisa da help e card: i CoInn si ricevono solo su
vittoria e l'importo definitivo viene calcolato a fine partita; niente «saldo maturato».
`AIGameMessage` associa esclusivamente `(group_id, message_id)` alla sessione:
verdetti e riepiloghi v2 vengono registrati dopo l'invio Telegram, in una nuova
transazione, e restano reply target dopo restart. Un errore nella registrazione
non annulla il turno né duplica l'invio; `/aldusgame` permette di riprendere. Un reply
a una partita conclusa non passa alla nuova e non attiva la chat normale.
La tabella `ai_game_messages` viene creata da `Base.metadata.create_all()` allo
startup ed è inclusa nell'export basato sui metadata; nessun backfill dei vecchi
verdetti per euristiche sul testo. Nessuna nuova dipendenza da Redis.

Una chiamata AI non deve mai tenere aperta una transazione: claim atomico con token →
commit → rete → complete/release condizionale. Un errore del provider non consuma la
quota. Il ledger è autorevole: partecipazione, contatori e settlement derivano dai turni
validi persistiti. La policy v2 assegna 5 domande e 2 tentativi per persona, 10 XP uncapped
a ogni partecipante valido alla chiusura e CoInn uguali solo su vittoria; il resto resta
non distribuito. Crediti CoInn, XP, ledger e allocazioni condividono una transazione e un
errore di un partecipante fa fallire il settlement, che resta ritentabile.

Le decisioni AI usano `StructuredAIProvider`, JSON Schema e validazione di
dominio successiva. Il validatore locale separa vincoli di tipo/union, struttura
degli oggetti e visita ricorsiva di proprietà/array, senza cambiare il sottoinsieme
di schema supportato. Precedenza degli errori invariata: tipo, enum, struttura
dell'oggetto (required e campi extra), poi figli in ordine di dichiarazione.
Il prompt riceve input utente delimitato/non attendibile;
nessun corpo grezzo o reasoning arriva a Telegram. I match canonici e gli alias sicuri
restano locali e deterministici; solo i titoli plausibili non riconosciuti possono
essere promossi dal giudice strutturato. La sorgente primaria del gioco segreto v2 (20 Domande è
legacy v1) è IGDB, ma
**mai nel path di creazione/gioco**: `services.igdb_catalog` sincronizza al massimo
ogni 24 ore un set qualificato dentro `AIGameCatalogEntry`, poi gli handler leggono
solo PostgreSQL. OAuth e fetch avvengono prima della transazione; la pubblicazione
del nuovo snapshot è atomica. Un errore di rete/rate limit/schema o un risultato
sotto `IGDB_MIN_CATALOG_ENTRIES` conserva integralmente la cache precedente.

Il quality gate importa, ordinati per `total_rating_count`, soltanto i primi
`IGDB_CATALOG_SIZE` (default 300) che siano main game già pubblicati, senza parent
o versione, con descrizione ≥160 caratteri e almeno `IGDB_MIN_RATING_COUNT`
valutazioni. Non filtrare per nazionalità o anno: notorietà e dossier decidono se
un titolo è giocabile. Il CSV e il fallback integrato da 24 giochi restano attivi
quando IGDB non è configurato o la cache è vuota. Qualunque sorgente viene copiata
dentro la sessione, così una partita già creata non cambia dopo restart o sync.
`AIGameCatalogDraw` conserva le estrazioni anche quando una
sessione viene eliminata: si sceglie tra i titoli meno usati, senza ripetizione
immediata, completando un giro prima di iniziarne un altro; un table lock
PostgreSQL serializza le creazioni concorrenti per non estrarre dallo stesso
stato del ledger. Le risposte del gioco segreto v2 (20 Domande è legacy v1) sono
`si`/`no`, oppure `non_lo_so` quando i dati non bastano, renderizzate localmente;
`usa_risposta` resta il segnale interno per le proposte di titolo. `non_lo_so`
rilascia il claim senza ledger, quota, partecipazione o penalità: non è un errore
provider e non attiva fallback. `forse` resta nell'enum soltanto per leggere i dati
storici, viene mostrato come NON LO SO e non è ammesso nel nuovo schema. Nessun
rimborso retroattivo né riscrittura dei turni già registrati. Prompt v4 e schema
`twentyq-verdict-v2` distinguono assenza di informazioni da negazione; il dataset
v2 dà prove negative esplicite ai casi NO, conservando v1 per confronti storici.
L'astensione riduce risposte speculative ma non certifica la correttezza dell'AI;
il runtime OpenRouter applica thinking `low` e aggiunge 1024 token di margine al cap di risposta. I log del provider non devono mai includere
content, reasoning o `thoughtSignature`, ma solo metadati operativi e conteggi token.
Dal prompt `twentyq-question-v2` la cronologia da quattro turni è codificata come
colonne/righe, conservando ogni domanda e verdetto; sotto questa soglia mantiene
gli oggetti originali. L'adapter Groq, solo per eval offline, aggiunge 512 token di margine al limite
di risposta perché GPT-OSS conta il reasoning nello stesso tetto. Il codice
esatto `json_validate_failed` su HTTP 400 è `invalid_schema`, così un errore di
generazione non apre il breaker di configurazione per 15 minuti. Gli altri 400
restano `configuration`. Vedi `docs/ai-token-audit-2026-09-15.md` per misure e fonti.
Il factory runtime costruisce soltanto OpenRouter, anche con vecchie catene nel `.env`, soggetto al cap
globale e al lane cap. Budget e audit usano sessioni tecniche prompt-free: sono l'eccezione
esplicita al normale owner handler. `scripts/eval_twenty_questions.py` è un harness opt-in
separato dal runtime.

#### Storico e grafie dei titoli (17 novembre 2026)

Lo storico pubblico proviene dal ledger append-only, non dalla selezione del contesto AI.
`get_game_view(history_page=...)` legge colonne, conta tutti i turni e restituisce al
massimo sei voci cronologiche per pagina, numerate e con verdetto esplicito. Le pagine
precedenti restano consultabili; un aggiornamento apre l'ultima pagina senza cancellare
le altre. L'input lungo resta abbreviato nella card per rispettare il limite Telegram.
La card live e quella finale mostrano l'ultima pagina. Se ce ne sono altre, un solo
bottone apre il lettore personale in DM dalla prima pagina. Le callback pubbliche
`tqhistory` già pubblicate verificano stato, indice, gruppo e anchor esatti e
aprono lo stesso link: non fanno più edit pubblici. Le callback nel privato
modificano solo il messaggio del lettore nella sua chat, con controllo del bottone
di origine. Lettura e navigazione richiedono partita v2 running/finished pubblicata
nel gruppo effettivo e membership verificata anche in caso di errore API (fail
closed); il ban resta applicato dal middleware. Chiudere la transazione prima
di chiamare Telegram. Lo storico rimane nel ledger, non nella FSM; nessun fetch del
settlement, mutazione, chiamata AI, invio pubblico o nuovo archivio per sfogliare.
Il trasporto è solo DM: nessun invio effimero non collaudato.

`title_matcher` accetta formattazione, accenti, numeri romani finali e sigle di titoli
numerati (GTA5 / Grand Theft Auto V). Non applica distanze fuzzy o tagli di sottotitoli;
X non diventa 10. Gli alias espliciti rimangono autorevoli. Nel path v2 il caller può
richiedere `submit_guess(defer_uncertain=True)`: su un miss plausibile restituisce
`GuessClaim`, da committare prima della rete. Il giudice esistente riceve titolo
canonico, candidato e al massimo ~850 caratteri pubblici identificativi dal dossier
(anno IGDB preservato per distinguere reboot omonimi), mai domande o chat. JSON inerte e schema strict
`correct|series|wrong`, temperature 0 e thinking `medium` sui modelli reasoning noti;
stesso token allowance prenotato, lane `openrouter_other` e cap globale invariati.
Gli altri utilizzi del giudice e le domande SÌ/NO non cambiano effort. Nessun retry
automatico. Il reasoning maggiore non certifica l'identità del gioco.

`complete_guess` ricontrolla lock, scadenza, kind e token. Solo `correct` registra
la vittoria nella stessa transazione del settlement; `series` non vince. Provider
non disponibile/schema invalido/budget esaurito rilasciano soltanto il proprio claim:
nessun turno, tentativo, partecipazione o penalità. Risultati tardivi, replay e chiusure
concorrenti non possono sovrascrivere altri claim né duplicare premi. Il metodo
`submit_guess` senza defer conserva l'adapter locale per caller legacy/test tecnici.
