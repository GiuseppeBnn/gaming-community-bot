# Piano per Sol — prima consolidare, poi giocare

**Consegna iniziale: solo M1, sul ramo di lavoro di test.** M2 e M3 sono i passi successivi del consolidamento; N1–N4 sono proposte in ordine di complessità **per chi gioca**, non un'autorizzazione a costruirle tutte. Una modifica verificabile alla volta. Non fare push, deploy, cambi a BotFather o invii reali per conto di utenti senza richiesta. Produzione fuori ambito.

## Il patto con chi gioca

- Deve bastare una frase per capire la prima azione. La profondità viene da ciò che puoi dedurre o fare, non dal regolamento.
- Il gruppo è asincrono: niente ruolo indispensabile affidato a chi potrebbe non tornare. Niente ping per convincere le persone a giocare.
- Il gesto del giocatore deve produrre qualcosa: un'informazione, una prova, una scorciatoia, una build. Non una barra che cresce perché venti persone hanno premuto lo stesso tasto.
- Niente CoInn/XP nuovi per comprare partecipazione ai pilot. Alduino può avere carattere, ma non spiega la battuta e non decide dopo la partita quale fosse la risposta.

## M1 — Aldu’s Game: storico personale, partita pubblica

**Situazione verificata.** In `src/handlers/twenty_questions.py`, `cb_game_history` modifica il messaggio ancorato nel gruppo. Due lettori si spostano la pagina a vicenda. Invece il dato è già corretto: `get_game_view(..., history_page=...)` in `src/services/ai_game_service.py` restituisce pagine cronologiche stabili da sei turni. Non riscrivere il ledger o la query per risolvere un problema di presentazione.

**Contratto visibile.** Chi apre il gruppo vede la pagina più recente e può rispondere come oggi. Quando ci sono pagine precedenti compare un solo ingresso: **«📖 Sfoglia lo storico»**. Il lettore parte da pagina 1, vede numeri di turno, domande, tentativi e verdetti, naviga avanti/indietro nella propria vista. Una nuova domanda aggiorna solo la card pubblica; non cambia la pagina di chi legge. A partita chiusa lo storico rimane consultabile; a partita aperta non contiene titolo segreto, dossier o alias. Nessuna nuova slash command.

### Sequenza di lavoro

1. **Fissare la regressione.** Leggere `CLAUDE.md`, le sezioni pertinenti di `STEERING.md`, `tests/integration/test_aldusgame_improvements.py`, i test access/roles e `src/utils/twenty_questions_view.py`. Distinguere nei test la pubblicazione legittima della card dall'edit provocato dalla sola lettura. Scrivere prima il caso che oggi fallisce: A sfoglia, il bot non edita il messaggio del gruppo.
2. **Preparare la strada affidabile: lettore in privato.** Riutilizzare il normale deep-link del bot (per esempio payload `tqh_<id>`), non un URL esterno. Validare intero positivo entro il range DB, gruppo effettivo, partita v2 pubblicata, stato running/finished, utente ammesso. Link inoltrato non equivale ad accesso. Il guard generico in `src/middlewares/group_guard.py` ammette su errore remoto: per questo lettore non rivelare lo storico se la membership non è verificabile; controllare l'eventuale helper stretto già usato dalla staffetta prima di duplicarlo. Rispettare ban e onboarding. Nessun DM spontaneo.
3. **Non interrompere altri giochi.** In `src/handlers/common.py`, `cmd_start` chiama `leave_answering` prima del normale dispatch. Inserire il solo percorso di consultazione dopo i controlli di accesso ma prima di questo effetto collaterale. Provare che leggere lo storico non azzeri la modalità di risposta durante Sound Quest, né bozze admin, tempo o tentativi. Non cambiare la semantica degli altri deep-link.
4. **Un solo rendering personale.** Riutilizzare la formattazione HTML sicura dei turni e il DTO pubblico. Titolo della vista, pagina, turni, navigazione: non ricopiare tutta la card e la spiegazione dei premi a ogni tap. La pagina è nel callback, non in un cursore condiviso, né nello stato FSM del giocatore. Verificare di nuovo il contesto su callback. Gestire doppio tap, messaggio non modificabile e pagina non valida senza post sostitutivi nel gruppo. Niente tabella, Redis, modello AI o servizio generico di paginazione nuovo per questo.
5. **Spike effimero circoscritto.** Provare anzitutto con mock il contratto Telegram attuale e quello esposto dal pin `aiogram==3.30.0`; il pacchetto locale espone ancora i due campi separati per destinatario e callback. Poi, con tester consenzienti, verificare sul bot di test apertura, identificativo restituito ed edit della pagina effimera **sul dispositivo di chi ha toccato**. Il rendering non deve dipendere dalla consegna. Se la compatibilità richiede un upgrade trasversale, se il client non rende i bottoni o se la consegna è incerta, chiudere lo spike: rilasciare il lettore via link privato. Non mantenere un fork del client. Non riprovare l'invio omettendo i parametri effimeri: diventerebbe pubblico. Se lo spike riesce, rendere comunque raggiungibile il lettore privato, per esempio dal riepilogo privato di `/aldusgame`, senza aspettare un errore rilevabile dal server.
6. **Compatibilità e chiusura.** I vecchi `tqhistory` delle card già pubblicate non devono più spostare la card per tutti: verificare gruppo, partita e ancora, quindi offrire la via personale o indicare come aprirla. Mantenere reply alle card e ai verdetti, separazione gioco/admin e ultimo aggiornamento pubblico anche in caso di vittoria o scadenza. Nessuna mutazione di turni, quote, XP o pagamenti sulla lettura. Terminare la transazione DB prima di chiamare Telegram. Documentare trasporto realmente supportato e procedura per tornare al solo DM.

### Definizione di «finito» per M1

| Prova | Risultato richiesto |
| --- | --- |
| 0, 1, 6, 7 e 13 turni | Nessun bottone inutile; tutte le pagine raggiungibili in ordine, niente turno perso/duplicato; escaping dei testi utente. |
| A è a pagina 1, B a pagina 2, C gioca; arriva anche un doppio tap | A e B non si spostano a vicenda. La card pubblica mostra il turno di C. Le letture non producono alcun edit pubblico, chiamata AI o accredito. |
| A chiude e riapre Telegram; sessione chiusa mentre B sfoglia | Lo storico è riapribile dalla fonte persistente; niente ripresa del gioco chiuso o secondo pagamento. |
| Link inoltrato, non membro, bannato, gruppo errato, bozza/legacy, callback contraffatta, errore membership | Nessun dato o indizio rivelato. Messaggio neutro; nessun effetto su altri giochi. |
| Card emessa dalla versione precedente; client privo del percorso effimero | Rimane una via comprensibile e personale; nessun salto di pagina pubblico. |

**Verifica:** test mirati su storico, accessi, ruoli, rendering, deep-link e non interferenza Guess/Sound; poi lint, tipi e CI completa con i gate del progetto. Usare token finti; test PG solo su DB usa-e-getta. QA manuale proposta: due lettori (mobile e Desktop), terzo giocatore, almeno sette turni. Annotare client, esito e comportamento al riavvio; non raccogliere contenuti della chat. Se manca il collaudo umano, segnalarlo come non verificato. Consegna di Sol: diff M1, test eseguiti, limiti reali e raccomandazione effimero/DM. **Fermarsi qui per la revisione.**

## M2 — Telefono senza fili: il finale deve funzionare anche per gli spettatori

- Nel gruppo lasciare un finale stabile: prima e ultima immagine accostate, con etichette leggibili; nel privato **«Com'è successo?»** fa sfogliare la catena senza cambiare il finale agli altri. Non mostrare immagini o descrizioni future durante il gioco. Non cambiare cosa ricevono l'autore e il successore.
- Partire da `src/handlers/telephone.py` (`publish_card`, `_gallery`, `gallery`) e dai `file_id` persistiti. Fare una prova di leggibilità sul telefono prima di introdurre un compositore: immagini intere senza crop distruttivo, limiti a byte/pixel e memoria, niente archivio permanente. Comporre dai due originali una sola volta a fine evento, riutilizzare il risultato per le letture. Se manca un originale o la composizione fallisce, conservare il finale esistente e offrire il percorso privato: mai rigenerare a pagamento. Non spedire un album su ogni aggiornamento.
- Accettazione: 0 tappe = chiusura testuale; 1 = foto singola; 2–4 = confronto reale e catena ordinata. Due spettatori indipendenti, restart durante il finale, callback precedente, nessun doppio annuncio e nessun costo AI aggiuntivo. Con `TELEPHONE_ENABLED=false` anche i nuovi link restano invisibili/inutilizzabili. Se il confronto è illeggibile su mobile, preferire la singola foto con lettore privato a un collage decorativo.

## M3 — Controllo dell'esistente, non redesign

Percorrere **come giocatori** questi casi; aprire un fix solo se si osserva un difetto riproducibile:

- **Trivia Nerd:** riaprire il poll a metà e dopo il timeout; distinguere «continua» da «finito», senza riavviare il timer. Non riaprire il dibattito sul formato dei quiz.
- **Guess the Game / Sound Quest:** entrare tardi, ottenere «saga corretta», uscire, consultare un'altra vista e riprendere; ripetere dopo scadenza. Devono essere chiari tentativi rimasti e prossima azione, senza dover chiudere manualmente una vecchia partita.
- **Locanda:** offrente, destinatario e spettatore leggono lo stesso annuncio. Solo il destinatario consuma quella scorta; doppio tap non duplica nulla. Verificare identità leggibili anche senza username e riscontro immediato anche con AI indisponibile.

Uscita: breve tabella scenario/esito/evidenza, non un nuovo sistema di telemetria. Se i percorsi sono già buoni, chiudere M3 senza codice.

## Novità — una prova giocabile per volta

| Ordine | Unica istruzione iniziale | Cosa provare prima di investire |
| --- | --- | --- |
| **N1 · Trova il glitch** | «Questo replay è impossibile. Segna il fotogramma che lo tradisce.» | Una meccanica, una prova visiva, verdetto spiegabile anche a chi non conosce il titolo. |
| **N2 · Misteri di Alduino** | «Confronta il tuo reperto con quello degli altri.» | Se la discussione produce una deduzione che nessun singolo indizio permetteva. |
| **N3 · Il Fantasma del Salvataggio** | «Attraversa la porta mentre il mio fantasma tiene giù la pedana.» | Se le azioni di qualcuno assente aiutano davvero un secondo giocatore. |
| **N4 · Patch Notes giocabili** | «Cambia una regola e fammi giocare la tua versione.» | Se gli altri vogliono *giocare* la variante, non soltanto leggere il meme finale. |

**N1: il primo contenuto viene prima del codice.** Preparare tre cartucce originali brevi, con immagini leggibili su telefono e fatti fissati dall'autore. Esempio: una speedrun senza tagli, tre fotogrammi numerati con il contatore dei frame. La regola visibile è «due dash devono iniziare a distanza di almeno 60 frame». Primo dash a 120, salto a 145, secondo dash a 172. Il terzo fotogramma smentisce la run: 52 frame, non 60. Il reveal sovrappone i due istanti e il delta. Gli altri casi devono richiedere un ragionamento **diverso**, non la stessa sottrazione con una skin nuova: per esempio linea di vista su una minimappa o ordine impossibile dei checkpoint. Non usare errori casuali di un generatore come «soluzione». Se due interpretazioni rispettano le regole, scartare il caso, non discutere col giocatore. Pilot manuale riutilizzando immagini e quiz esistenti, risposte individuali, poi reveal nel gruppo. Nessuna Mini App. Prima di costruire un motore dedicato, cercare due segnali: qualcuno cita spontaneamente la prova e qualcuno torna a giocare il secondo caso senza premio. Se vince chi conosce la trivia del titolo o legge testo microscopico, rifare il contenuto.

**N2: un caso chiuso, non un giallo infinito generato dall'AI.** Tre reperti complementari, una contraddizione verificabile, nessun ruolo esclusivo. Esempio: percorso dichiarato, registro di apertura di una scorciatoia, tempo di passaggio; solo sovrapponendoli si vede quale split è falso. Reperto rivedibile; dopo una scadenza i pezzi necessari diventano pubblici anche se qualcuno è uscito. Usare il trasporto che ha superato M1. L'AI può rifinire la voce di un testimone prima del pilot; fatti, soluzione e chiusura restano deterministici. Fermarsi se il gruppo si limita a votare a caso anziché confrontare prove.

**N3: primo progetto che giustifica una Mini App.** Prototipo: una stanza, quattro mosse, niente riflessi o connessione simultanea. Eco iniziale di Alduino; registrare le mosse, non il video o lo schermo dell'utente. Due ingressi concorrenti non cancellano un'eco utile. Simulazione deterministica e verificata lato server; link di partita non è un permesso. Solo qui stimare HTTPS, verifica di firma/freschezza di `initData`, accesso del membro, compatibilità touch/Desktop e manutenzione. Prima provare la stanza con due persone in orari diversi; niente mondo persistente, WebSocket, editor, nuovi premi o economia.

**N4: costruire soltanto se N3 viene rigiocato.** Una scena e tre modificatori predefiniti; anteprima/ripristino prima di proporre la build. Esempio: consegnare un boccale in una stanza in cui i tappeti conservano l'inerzia. Il gruppo deve poter riprovare esattamente la variante pubblicata. Vietato eseguire codice degli utenti o generato da un LLM. Un eventuale commento di Alduino descrive il replay dopo la partita, non sostituisce il gioco.

## Riferimenti per Sol

- Telegram: [messaggi effimeri, limiti di consegna e condizioni delle risposte](https://core.telegram.org/bots/api#ephemeral-messages-and-commands); [modifiche ai parametri](https://core.telegram.org/bots/api-changelog#august-24-2026). Ricontrollare versione effettiva e client al momento dello spike.
- Solo per N3: [Mini App da link di gruppo](https://core.telegram.org/bots/webapps#direct-link-mini-apps) e [validazione dei dati di lancio](https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app).
- Repo: `docs/product-shortlist.md` conserva le decisioni approvate, non i concept di questo piano; `docs/telephone-2026-11-12.md` descrive gli invarianti della staffetta. Non promuovere automaticamente le proposte a requisiti.
