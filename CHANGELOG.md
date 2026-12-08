# Changelog

Modifiche rilevanti al bot. Formato ispirato a
[Keep a Changelog](https://keepachangelog.com/it/1.1.0/).

## [Unreleased]

- **Fuori campo** (pilot, spento per default): in una variante di Guess scegli dove
  guardare nello screenshot e provi il titolo direttamente nella Mini App. Alla
  chiusura il gruppo vede la soluzione e le prime piste scelte, senza nuovi premi.
- Aldu’s Game: la card del gruppo resta sull’ultima pagina; lo storico si sfoglia in privato senza interrompere Guess the Game o Sound Quest.
- Telefono senza fili: il finale mostra prima e dopo affiancati. **Com’è successo?**
  apre la catena in privato senza spostare la card del gruppo né spendere crediti AI.

### Manutenzione
- **Pubblicazione delle card di gioco** — Aldu’s Game rilegge una sola volta la
  vista per ogni aggiornamento live e non ripubblica una card già identica.
  La lettura privata del Telefono senza fili non ripubblica il finale né l’annuncio.
- **Riduzione della complessità senza cambi funzionali** — navigazione `/start`
  suddivisa per responsabilità con whitelist e gate admin condiviso; validazione
  JSON AI separata per tipo, struttura e ricorsione; requisiti dei trofei senza
  parametri raccolti negli stessi template. Preservati link storici, permessi,
  testi, precedenza degli errori, transazioni, configurazione e policy AI.

### Corretto
- **Telefono senza fili** — un rifiuto della richiesta immagini non chiude subito
  la staffetta: resta un invio manuale con una scena diversa. Il bot non ripete
  la richiesta rifiutata, conserva il limite di due tentativi per tappa e
  distingue rifiuto, moderazione e configurazione nei log senza esporre contenuti.
- **Guess the Game / Sound Quest** — chi arriva tardi vede la prima scadenza fra
  quella personale e quella del round. Oltre quella del round non si entra e
  non si spendono tentativi, anche se la chiusura automatica deve ancora partire.
- **Trivia Nerd** — riaprire un sondaggio appena chiuso aspetta l'esito di Telegram
  dentro la finestra già prevista; non scarta un voto in transito e non resetta il timer.
- **Immagini: rimosso il fumetto obbligatorio** — resa cinematografica e di default
  fotorealistica, con texture, materiali, luce e profondità curati; rispettati mezzi
  visivi espliciti e soggetti fantastici. Stesso modello, PNG 1K, step, budget e timeout:
  nessuna attesa artificiale o chiamata AI aggiuntiva.
- **Aldu's Game: storico completo e titoli equivalenti** — domande/risposte numerate
  e sfogliabili senza perdere quelle vecchie, anche dopo la chiusura. Grafie sicure
  come GTA5/Grand Theft Auto V riconosciute localmente; titoli ambigui al giudice
  strict con reasoning medio e cap invariati. Claim committato prima della rete,
  errore senza consumo del tentativo e completamento protetto da scadenze/replay.
- **Telefono senza fili: finale prima/dopo e resa visiva** — confronto tra prima
  e ultima immagine e accesso alla catena completa nella stessa card. Preservati
  risultati privati agli autori e vecchie callback. Prompt visivo più ricco e
  16 step raccomandati su FLUX 3 Image Klein soltanto se dichiarati dall'endpoint;
  nessun LLM aggiuntivo, cambio modello, aumento di risoluzione, cap o timeout.
- **Locanda: destinatario e consumazione riconoscibili** — annuncio con nome
  cliccabile in evidenza, popup modale di conferma e card aggiornata dopo il consumo.
  Battuta di Alduino post-commit sulla corsia AI light, payload senza dati personali,
  throttle 60s e fallback locale. Nessun retry paid o doppia generazione sui replay;
  consumi personali privati, senza nuovi post gruppo o modifiche a premi e acquisti.
- **Telefono senza fili: rollout completamente nascosto** — `TELEPHONE_ENABLED=false`
  nasconde tipo-evento, programmazione, inline, riferimenti nei manuali e comando
  immagini, anche per gli admin. Vecchi link/callback/reply e pubblicazione bloccati;
  task disabilitati saltati senza notifiche o generazioni. Default spento, dati
  conservati, sviluppo su test senza escludere file dai merge.
- **Comandi Aldu's Game** — `/aldusgame` per giocare e consultare lo stato,
  `/gestisci_aldusgame` per la gestione privata admin. Menu, aiuto, istruzioni e
  documentazione allineati; link di gestione esistenti, dati e regole invariati.
- **Trivia Nerd: comandi e presentazione coerenti** — comando pubblico `/trivianerd`
  e famiglia admin `/crea_trivianerd`, `/avvia_trivianerd`, `/chiudi_trivianerd`.
  Menu, manuale pubblico unico, hub, inviti e avvisi aggiornati. Nuovi deep-link
  `*_trivianerd` e `trivianerd_<id>`; link storici ancora supportati. Identificatori
  persistiti, callback, timer, classifica e premi invariati.
- **Scheduler: rollback isolati per task** — discovery con soli ID e sessione nuova
  per ogni esecuzione, evitando `MissingGreenlet` sul task successivo dopo errore,
  skip o hook. Stato/scadenza ricontrollati prima di eseguire; cancellazioni e
  riprogrammazioni rispettate. Retry, esiti e logica dei premi invariati.
- **Messaggi del gioco segreto di Alduino** — scadenze nel fuso della community,
  istruzioni condivise e avviso premi senza dettagli tecnici del pool. Comando di gioco
  `/gioco_alduino`, richiamato in fondo a card e riepiloghi.
  Nessuna modifica al calcolo dei premi o ai timestamp persistiti.
- **Gioco e gestione separati** — `/gioco_alduino` mostra stato e gioco a tutti,
  admin inclusi; `/gestisci_gioco_alduino` apre la gestione privata solo agli admin.
  «Vedi partita» riusa la vista pubblica. Testo dei premi riscritto in italiano semplice.
  Argomenti/reply di gioco e quote condivisi, consultazione privata senza turni o
  pubblicazioni nel gruppo; deep-link e mutazioni di gestione sempre protetti.
- **Vecchio riepilogo del creatore quiz** — un bottone senza più la sua FSM o
  bozza valida viene rifiutato senza errori e senza sovrascrivere altri flussi.
- **Fallback errori aiogram** — contesto estratto dal vero `Update`, non da un
  attributo inesistente. Messaggi, callback e voti preservano l'errore originale
  nei log, con ID update; regressione verificata anche nel dispatcher reale.
- **Navigazione tra giochi privati** — Guess/Sound non intercettano più i comandi;
  un nuovo link libera la sola modalità di risposta senza azzerare tempo o tentativi.
  Ripresa scaduta rifiutata subito e vecchi bottoni «Esci» innocui per le nuove FSM.
- **`/programmati` solo admin e privato** — nel gruppo soltanto il link, permessi
  ricontrollati all'apertura; vecchi bottoni di gestione nel gruppo non operativi.
- **Guard membership sugli update reali** — legge anche il payload del contenitore
  `Update` ricevuto da `dp.update`, preservando l'oggetto inoltrato al dispatcher.
  I voti dei quiz privati passano dallo stesso controllo dei messaggi privati.
- **Staffetta e timeout immagini** — gli errori transitori non eliminano subito
  la partita: pausa di due minuti e una sola ripresa manuale, con fence SQL nuovo
  e massimo due job per tappa anche cambiando utente. Timeout immagini fino a
  120s, diagnostica HTTP/tempi senza contenuti e migrazione idempotente del contatore.
  Nessun retry automatico pagato né aumento del budget.

### Aggiunto
- **Locanda sociale, prima tranche** — scorte reali consumabili e `/offri` in reply:
  scelta/conferma private, acquisto regalo o trasferimento dalla dispensa, ricevute
  persistenti e consumazione riservata al destinatario. Storico e trofei preservati,
  vecchie scorte compatibili senza backfill, limiti anti-spam persistenti, annuncio
  ritentabile senza nuovi addebiti. Nessun bonus ai giochi, LLM o evento natalizio.
- **Saga corretta in Guess/Sound** — feedback distinto per serie o capitolo diverso,
  senza vittoria né soluzione rivelata. Un solo giudizio AI con enum strict,
  cache condivisa e normale consumo del tentativo; alias admin ancora autorevoli.
- **`/immagine <descrizione>` (solo admin)** — comando case-insensitive per
  provare il generatore della staffetta senza eventi. Stesso modello/stile,
  budget condiviso, audit senza prompt e nessun retry automatico.
- **Telefono senza fili (opt-in test)** — quattro passaggi testo/immagine in
  privato, staffetta aperta senza roster, prenotazioni SQL atomiche e scadenze
  persistenti. Finale sfogliabile nella card del gruppo con una sola notifica.
  Immagini OpenRouter con listino verificato, tetto per immagine e budget mensile
  condiviso; niente retry pagati automatici, premi CoInn/XP o attivazione in prod.
- **Gioco di Alduino senza scroll** — `/gioco_alduino` mostra stato e quote agli
  utenti; accetta direttamente domande o `RISPOSTA: titolo`. Anche i nuovi
  verdetti e riepiloghi diventano messaggi a cui rispondere, con associazione alla
  partita persistita nel DB. Le vecchie partite non dirottano reply sulle nuove.
  La gestione privata ha il comando admin dedicato `/gestisci_gioco_alduino`,
  con «Vedi partita» per consultare lo stato pubblico; il gioco resta giocabile tramite reply.
- **Una partita per gruppo** — avvii manuali e programmati serializzati su
  PostgreSQL. Eventuali partite parallele preesistenti restano intatte: il comando
  segnala l'ambiguità finché un admin non chiude quelle in eccesso.

### Modificato
- **Classifiche complete** — nessun taglio implicito ai primi dieci in ricchezza,
  livelli, trofei e risultati Trivia/Guess/Sound. Pagine navigabili nelle viste
  interattive, messaggi consecutivi negli annunci; HTML/emoji preservati e nomi
  recuperati in batch. Premi e criteri di partecipazione invariati.
- **Trivia Nerd con quiz nativi Telegram** — al posto dei bottoni a riga singola,
  opzioni fino a 100 caratteri, spiegazioni e timer nativo. Presentazione condivisa
  con la prova admin, senza scritture in classifica durante le prove. Mapping
  sondaggio/giocatore persistente, deduplica SQL, ripresa senza reset del timer e
  recupero delle scadenze con lo scheduler esistente. Premi e randomizzazione invariati.
- **Attività nel contesto di Alduino** — scadenze dai task di chiusura/lock/expiry
  associate all'evento corretto e rese in ora locale; data corrente esplicita nel
  dossier live. I sondaggi in corso entrano nella discovery pubblica, senza link
  privati fittizi. I timer operativi restano esclusi dagli avvii in programma.
- **AI per compito** — Ling 3.0 Flash senza thinking per maestro/drama/insulta;
  GLM invariato per gli altri fun e giochi, chat con profilo high/allowance 2048
  indipendente dai giudici. Cooldown AI a 10 s. Ling Tiny provato e scartato per qualità.
- **Card del gioco più snella** — SÌ/NO espliciti, NON LO SO senza consumo,
  nessun nuovo FORSE, eliminato il tempo residuo statico mantenendo la scadenza.
- **OpenRouter-only** — tolte le catene gratuite dal runtime chat/fun/gioco, anche
  con vecchi `.env`. Giudice Guess/Sound sullo stesso GPT-OSS 120B via adapter
  structured condiviso, ora contabilizzato nel cap; niente retry applicativi
  dopo timeout ambiguo. Memoria locale, regole, quote, privacy e premi invariati.
  Scan prezzi e proposte di attività separati dalle decisioni di prodotto approvate.
- **Modelli AI aggiornati** — Qwen 3.8 27B su Groq e Gemini 3.8 Flash per chat
  e giudizi del gioco segreto; il vecchio default Groq viene migrato anche con
  `.env` preesistente. Gemini usa thinking compatibile, margine di ragionamento
  e payload senza sampling legacy. GPT-OSS strict e GLM paid confermati disponibili.
- **Prompt più mirati** — ruoli comici più brevi, Alduino ancorato a comandi e dati
  live senza azioni inventate, giudice v4 esplicito su negazioni e domande composte.
- **Alert recuperabili** — tentativi AI recuperati dal fallback nei log INFO;
  alert quando la route è esaurita. Reset di rete Telegram notificati solo se la
  sequenza dura almeno 60 s; errori auth/conflitti sempre immediati. Circuit breaker
  di 15 min per errori HTTP di configurazione, 60 s per quelli temporanei.
- **Semplificazione interna** — un solo percorso di audit/fallback nel router AI
  strutturato, validazione lunghezze condivisa tra quiz e guess, cooldown senza
  duplicazione; tag posseduti letti con una query invece di una per voce catalogo.
- **Robustezza** — annullamento task condizionato allo stato persistito, timer
  corrotti/interni esclusi dalla discovery pubblica, messaggi lunghi misurati in
  unità UTF-16, JSON AI invalido gestito come errore provider con contabilizzazione
  paid prudente.
- **Verdetti prudenti** — niente nuovi FORSE: SÌ/NO solo con elementi sufficienti,
  altrimenti NON LO SO, senza quota consumata, penalità sul premio o turno valido.
  Nessun secondo giudice né fallback paid per la sola incertezza. Dati storici
  conservati; schema e prompt versionati, dataset sintetico aggiornato a v2.
- **Token AI fuori dalla chat** — cronologia del gioco in colonne/righe da quattro
  turni, senza rimuovere dati; prefissi condivisi per regole del giudice e comandi
  comici. Groq structured ha margine separato per il reasoning; gli errori
  `json_validate_failed` non disabilitano il provider per 15 minuti. Modelli,
  contesto e output della chat normale invariati. Dettagli e limiti della verifica
  in `docs/ai-token-audit-2026-09-15.md`.
- **Reply Alduino selettivi** — conversazioni e risposte fun riconosciute tramite
  ID persistiti; eventi, risultati e notifiche non attivano la chat automatica.
  `/alduino` esplicito conserva il messaggio citato. Verifica fail-closed prima
  di cooldown/typing/AI, senza nuove tabelle o modifiche al budget/provider.
- **Alduino privilegia i gratuiti** — Groq → Gemini → OpenRouter, con 10 s per
  ciascun tentativo gratuito e deadline totale invariata a 30 s.
- **AI gratuita prima, GLM 5.3 Flash come fallback paid** — chat Groq → Gemini → GLM,
  comandi comici Groq → GLM; il router del gioco segreto conserva Gemini → Groq →
  OpenRouter con GLM e JSON schema strict. Giudice Guess/Sound invariato.
- **Failover text bounded** — timeout free, deadline totale e circuit breaker condiviso
  per workload/provider/modello. Nessuna chiamata o prenotazione paid su successo free;
  cancellazioni ed errori di programmazione non attivano fallback.
- **Thinking GLM gestito nel budget** — `low` e allowance 1024 token inclusa nella
  prenotazione; transcript ambientale soltanto su ZDR e risposte pubbliche brevi.
  Cap globale 5 USD e partizioni giochi 4 USD / altro 1 USD invariati. I `.env`
  esistenti richiedono aggiornamento esplicito delle route e dei modelli.
- **Routing GLM costo/affidabilità** — rimossa la preferenza esplicita per la latenza;
  il routing adattivo OpenRouter privilegia prezzo ed endpoint senza outage recenti,
  mantenendo il tetto prezzo hard. Il gioco strutturato consente ora il failover
  tra endpoint dello stesso modello quando quello selezionato è saturo, conservando
  ZDR, schema strict, parametri richiesti e limiti di prezzo;
  prezzi massimi, ZDR, schema strict e singolo tentativo structured invariati.
- **Prefissi cache-friendly** — dati stabili prima dei campi variabili, senza
  affinità forzate, cache di risposte o contesto rimosso; budget conservativo e
  cache hit contabilizzati dal provider.
- **Reference Alduino compatta senza perdita di informazioni** — eliminata solo
  la sintassi bare duplicata; tutti i comandi pubblici, manuali e alias restano
  nel prompt e le guide Telegram sono invariate.

## [1.9] - 2026-09-13

### Aggiunto
- **Guess The Game / Sound Quest — scheda informazioni (sola lettura)** — nuova
  vista che mostra il **recap completo** di un round senza poterlo modificare:
  risposta, tentativi, limite di tempo, chiusura, premi e **tutti gli indizi con
  il loro testo** (prima, nella scheda di gestione, degli indizi si vedeva solo
  «dopo N tentativi», non cosa dicevano). Serve a ricordarsi cosa si è preparato
  dopo aver programmato o pubblicato l'attività. Si apre da due punti: dagli
  **Eventi**, aprendo il round, con il pulsante **👁 Info**; e da **`/programmati`**,
  dove ora si **tocca l'attività** per aprire una schermata con «👁 Guarda info»,
  «❌ Annulla» e «⬅️ Indietro» (il tasto per annullare è stato spostato lì dentro).

### Corretto
- **`/trasferisci` non funzionava in chat privata** — digitando l'`@username` con
  maiuscole/minuscole diverse da quelle salvate (frequente in privato, dove non
  c'è il completamento automatico dei membri del gruppo) il bot rispondeva «utente
  non trovato». Ora la ricerca per username **ignora maiuscole/minuscole** (come già
  altrove nel bot). Stessa correzione applicata a **`/credita`** e alla risoluzione
  dei destinatari via `@username` dei comandi admin (es. `/ban`, `/addebita`, `/warn`).
- **Manda premi — pulsante «Cerca» doppio** — nella dashboard `/admin` → 💰 Economia
  → «🎯 Manda premi», dopo aver premuto «🔍 Cerca» compariva un **secondo** pulsante
  «🔍 Cerca» che, se premuto, dava errore. È stato rimosso: nella schermata di
  ricerca resta solo «📋 Lista completa» per tornare all'elenco.

## [1.8] - 2026-08-30

### Aggiunto
- **Guess The Game / Sound Quest — descrizione** — in creazione si può aggiungere
  una **descrizione** opzionale al round (un campo della scheda, come le grafie
  alternative: si tocca per compilarlo, si manda «-» per saltarlo). Quando c'è,
  viene mostrata **sotto il titolo** sia nell'annuncio nel gruppo sia all'avvio del
  gioco in privato. Come il titolo la leggono tutti: non va messa la soluzione.

### Modificato
- **Manda premi — selezione dei destinatari dalla lista** — nella dashboard
  `/admin` → 💰 Economia → «🎯 Manda premi», dopo aver scelto **XP** o **CoInn** e
  l'importo non si incollano più gli @username a mano: si **spuntano i membri dalla
  lista** (la stessa di 👥 Utenti, con scorrimento a pagine e **ricerca testuale**).
  A ogni scelta il bot chiede se aggiungere un'altra persona; alla fine una
  **schermata di riepilogo** mostra tutti i nomi selezionati e permette di
  confermare l'invio, aggiungere o rimuovere qualcuno, oppure annullare tutto.
  L'invio è possibile solo con almeno una persona selezionata. Premi, avvisi in
  privato e registrazione nell'audit log restano invariati.

## [1.7] - 2026-08-25

### Modificato
- **Guess The Game / Sound Quest — XP come il Trivia Nerd** — l'esperienza ora
  segue lo stesso schema del trivia: **20 XP di base a ogni partecipante** +
  **10 XP se si indovina** + il **bonus podio** (50 / 30 / 20 per 1°/2°/3°).
  L'XP viene assegnato **sempre**, anche nei round senza premi. Le ricompense in
  CoInn restano invariate (podio e consolazione a chi indovina; importo fisso a chi
  non indovina, solo se il round ha premi).

## [1.6] - 2026-08-24

### Modificato
- **Sondaggi — premio e chiusura nello stesso messaggio** — le righe
  «🏆 Premio… / 🏁 Si chiude il…» ora compaiono **sotto il titolo, nello stesso
  messaggio del sondaggio**, quando titolo + descrizione + queste righe stanno nel
  limite di **300 caratteri** di Telegram. Se non ci stanno, restano in un
  messaggio separato come prima.
- **Guess The Game / Sound Quest — i comandi non contano come tentativi** — se
  durante una partita si invia `/start` (capita ri-toccando «avvia» quando non ci
  si accorge che l'attività è già partita) o un altro comando, non viene più
  contato come tentativo: viene semplicemente ignorato e i tentativi restano
  intatti.

## [1.5] - 2026-08-24

### Aggiunto
- **Sondaggi — avviso del premio ai votanti** — alla chiusura di un sondaggio con
  premio, ogni votante premiato riceve ora un **avviso in privato** (come quando è
  un admin a mandare i premi a mano).

### Modificato
- **Guess The Game / Sound Quest — ricompense riviste** — chi **indovina** mantiene
  la **classifica identica** (podio 1°/2°/3° e consolazione a scendere tra i soli
  risolutori); chi **non indovina** riceve ora una **ricompensa fissa** di
  **25 🪙 CoInn + 10 ⚡ XP**, ma **solo se il round ha premi assegnati** (un round
  senza premi non dà nulla a chi non ha indovinato).
- **Ricompensa minima garantita a 25 CoInn** — per Trivia Nerd, Guess The Game e
  Sound Quest il minimo garantito dell'ultimo classificato è stato alzato da 1 a
  **25 CoInn**.
- **Sondaggi — descrizione** — ora si inserisce **subito dopo la domanda** e viene
  mostrata **sotto il titolo, nello stesso messaggio del sondaggio** (non più in un
  messaggio separato). Se domanda e descrizione insieme superano i **300 caratteri**
  (limite di Telegram), il bot lo segnala e chiede una descrizione più corta.
- **Comando `/daily`** — descrizione del comando semplificata nella guida.

## [1.4] - 2026-08-18

### Aggiunto
- **Manda premi a più utenti** — nuovo pulsante «🎯 Manda premi» nella dashboard
  `/admin` → 💰 Economia. Flusso guidato: scegli **XP** o **CoInn** → digita
  l'importo → incolla la lista degli **@username** (uno per riga). Gli utenti
  trovati vengono premiati e avvisati in privato; quelli non trovati sono
  segnalati nel riepilogo. Registrato nell'audit log.
- **Guess The Game / Sound Quest — premi a tutti i partecipanti** — anche chi
  **non indovina** ora entra in classifica e riceve CoInn (oltre agli XP di
  partecipazione che già prendeva). I CoInn seguono la stessa scala decrescente
  dei quiz, estesa a tutti: chi indovina resta sopra (podio 1°/2°/3° riservato a
  loro), i non-solver ricevono la consolazione a scendere. La classifica di
  chiusura mostra tutti, con i CoInn ricevuti e un segno «non indovinato».

### Corretto
- **`/quiz`, `/guessTheGame`, `/soundQuest` (admin)** — dal gruppo, il pulsante
  «gestisci in privato» ora porta **direttamente all'elenco** di quell'attività,
  invece di aprire tutta la dashboard `/admin`.
- **Trofeo «Ehi, ti sei svegliato finalmente!»** — ora viene assegnato
  retroattivamente a chi usa il bot ma non l'aveva ancora ricevuto (tipicamente un
  admin che aveva saltato la schermata delle regole). Nessun effetto per chi lo ha
  già.

## [1.3] - 2026-08-18

### Aggiunto
- **Comandi `/guessTheGame` e `/soundQuest`** — funzionano come `/quiz`: scritti
  da un utente mostrano i round attivi di quel tipo con il pulsante per giocarli
  in privato (o un messaggio chiaro quando non ce ne sono); agli admin mostrano
  la lista di gestione in chat privata. (Nel menù «/» compaiono in minuscolo
  perché Telegram lo impone, ma la grafia con le maiuscole funziona lo stesso.)
- **Sondaggi — premi ai votanti** — in creazione si può decidere se assegnare un
  premio a **ogni votante**: CoInn + XP (di default 25 🪙 + 10 ⚡, personalizzabili
  o nessuno). Il premio viene pagato alla **chiusura** del sondaggio.
- **Sondaggi — descrizione** — si può aggiungere una descrizione opzionale,
  mostrata nel gruppo insieme al sondaggio.
- **Sondaggi — chiusura programmata** — si può impostare una **data di chiusura**
  (`AAAA-MM-GG HH:MM`): all'orario scelto il bot chiude il sondaggio e annuncia
  nel gruppo l'**opzione vincente**. Se il sondaggio ha un premio la data è
  obbligatoria (è il momento in cui si paga); senza premio la data è facoltativa.
- **Sondaggi — gestione dagli Eventi** — dall'elenco si possono ora **eliminare**
  (come per Trivia Nerd, Guess The Game e Sound Quest) e ogni sondaggio ha una
  scheda con avvia / chiudi / programma chiusura / elimina.

### Modificato
- **Elenchi eventi (Trivia Nerd, Guess The Game, Sound Quest, Sondaggi)** —
  rimosso il codice `#numero` prima del titolo: nell'elenco si vede solo il
  **titolo** scelto in creazione.
- **Sondaggi senza premio né data** — restano sondaggi normali
  «spara-e-dimentica» come prima: pubblicati nel gruppo, senza chiusura
  automatica né premi.

## [1.2] - 2026-08-07

### Aggiunto
- **Trofei — Guess The Game** — tre nuovi traguardi sul podio: 🥉 *Indovina
  Chi?* (10 podi), 🥈 *Maestro dei Quiz* (50 podi), 🥇 *Aki-Alduino* (100 podi).
- **Trofei — Sound Quest** — tre nuovi traguardi sul podio: 🥉 *Buon Orecchio*
  (10 podi), 🥈 *Orecchio Assoluto* (50 podi), 🥇 *Shazam Umano* (100 podi).
  Si sbloccano, si annunciano e compaiono nella lista trofei come tutti gli altri.
- **Trofei — Guess The Game** — 7 traguardi in più: 🥉 *Veni, Vidi, Vici* (primo
  podio); *sotto i 30 secondi* 🥉 *Occhio di Falco* (×10), 🥈 *Ray Tracing Umano*
  (×50), 🥇 *Memoria Fotografica* (×100); e tre nascosti *arriva ultimo* 🥉 *Miope*
  (×10), 🥈 *Texture Incomplete* (×50), 🥇 *Schermo Spento* (×100).
- **Trofei — Sound Quest** — 7 traguardi in più: 🥉 *A caccia di indizi* (primo
  podio); *sotto i 30 secondi* 🥉 *Orecchie da mercante* (×10), 🥈 *Radar Sonar*
  (×50), 🥇 *Direttore d'Orchestra* (×100); e tre nascosti *arriva ultimo* 🥉
  *Rumore Bianco* (×10), 🥈 *Sordo come una Campana* (×50), 🥇 *Snake? SNAKE?!
  SNAAAAAKE* (×100).
- I trofei **nascosti** restano mascherati come «???» nel catalogo finché non li
  ottieni, poi si rivelano nella tua lista — come i «arriva ultimo» del Trivia Nerd.

## [1.1] - 2026-08-05

### Aggiunto
- **Guess The Game / Sound Quest** — la chiusura automatica del round si può
  impostare anche come **data assoluta** (`AAAA-MM-GG HH:MM`), oltre che in
  secondi dall'avvio. Se la data è già passata, il round non parte finché non la
  si aggiorna.
- **Guess The Game / Sound Quest** — il **tempo per giocatore** si può inserire
  anche in **minuti** (es. `5m`, `5 min`), oltre che in secondi.

### Modificato
- **Guess The Game / Sound Quest** — premi di default allineati al Trivia Nerd:
  **1000 / 500 / 250 / 100**.
- **Riepilogo premi** (tutte le attività) — rimosso il suffisso «→ min X» dalla
  consolazione; il minimo garantito continua a valere nel calcolo, sparisce solo
  dall'etichetta.
- **Trivia Nerd** — limite di lunghezza per ogni risposta ridotto a **30
  caratteri**, allineato a ciò che il bottone di gioco mostra davvero.

### Corretto
- **Sound Quest / Guess The Game** — il pulsante **«Esci dal gioco»** non blocca
  più il bot dopo alcuni tentativi: a fine partita restava un pulsante che
  nessun handler gestiva e lo spinner girava a vuoto.
- **Trivia Nerd** — le **risposte lunghe non vengono più tagliate** durante il
  gioco: la validazione consentiva 100 caratteri ma il bottone ne mostrava solo
  40 (allineata anche la prova admin).
- **Trivia Nerd** — la **descrizione** inserita in creazione ora compare
  nell'annuncio di gruppo e all'avvio della partita in privato; prima non veniva
  mai mostrata.
