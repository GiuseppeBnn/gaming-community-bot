# Fuori campo — pilot di Guess

**Obiettivo:** capire se scegliere *dove guardare* fa riconoscere e discutere un gioco in modo diverso dal vedere subito lo screenshot. Un solo pilot, niente portale. Non è il rollout del Fantasma del Salvataggio.

## Partita

1. In privato, un admin crea e salva un normale **Guess The Game** da `/eventi`. Nella scheda del round **pronto**, prima di avviarlo o programmarlo, apre **Configura Fuori campo**. Tocca uno dei nove riquadri, prova **il primo sguardo**, poi conferma. La conferma salva, **non** pubblica. Prima dell'avvio si può anche tornare a Guess classico.
2. **Avvia ora** o programma come al solito. Nel gruppo appare **Esamina il dettaglio**. Titolo dell'evento, descrizione e suggerimenti sono pubblicabili: non inserirci la soluzione.
3. La prima apertura crea la sessione solo dopo che l'immagine è disponibile. Il giocatore può indovinare subito oppure aprire fino a **due** riquadri che condividono un lato con la zona già visibile. Nessuna diagonale, nessun costo in monete o tentativi. I titoli usano contatore, alias, feedback saga, suggerimenti, cooldown e giudice di Guess.
4. Si può uscire e rientrare; scadenza personale, tentativi e riquadri non ripartono. Nel gruppo, alla chiusura manuale o programmata, il bot svela immagine e titolo, quanti hanno indovinato e quanti al primo dettaglio. Con almeno tre persone che hanno aperto un altro riquadro pubblica la distribuzione **aggregata** della prima scelta. Nessuna classifica di velocità, CoInn, XP o trofeo. I premi configurati restano disponibili solo tornando al classico.

## Attivazione (solo test)

Non serve un secondo processo bot, un frontend Node o uno storage immagini. Servono invece **un'origine HTTPS dedicata controllata dall'operatore**, un proxy verso il listener del bot e una **named Mini App** configurata per il *bot di test*. Il bot non può registrare il dominio o la Mini App in autonomia.

1. Preparare DNS e TLS per il sottodominio di test. Servire alla radice, con proxy verso `http://127.0.0.1:8086` sullo stesso host (la porta non va esposta su Internet). Non mettere una CDN/cache davanti a `/api`; non loggare header, body o dati Telegram. Per esempio, con Caddy già installato sull'host, nel blocco del solo sottodominio basta `reverse_proxy 127.0.0.1:8086`.
2. In BotFather, creare una **named Mini App** per il bot di test (non serve sostituire il menu comandi). URL: `https://<sottodominio-test>/`; ad esempio short name `fuoricampo`. Il nome **non è** l'username del bot né un URL.
3. Nel solo env di test impostare `FUORI_CAMPO_APP=fuoricampo` con il nome effettivo. Sul checkout con la nuova immagine, applicare `docker compose -f docker-compose.yml -f compose.focus.yml up -d --no-deps bot`. L'overlay pubblica solo su loopback. Il semplice pull di Watchtower **non** applica nuove porte o variabili. Il compose di base non pubblica alcuna porta.
4. Controllo senza credenziali: la root HTTPS mostra l'invito ad aprire da Telegram; una POST a `/api` senza dati di lancio deve rispondere **401**. Poi fare una vera apertura da Telegram come admin e come membro che abbia completato `/start`. Un link inoltrato non autorizza la lettura.
5. Per spegnere: chiudere prima i pilot in corso, rimettere `FUORI_CAMPO_APP=`, ricreare solo il bot col compose di base e togliere la route HTTPS. Nessun listener né pulsante nuovo. **Prima di tornare a un'immagine precedente alla feature**, chiudere i round pilota: il vecchio codice non conosce la distinzione dal Guess classico.

Lo schema PostgreSQL si aggiorna automaticamente, in modo additivo: partite esistenti classiche, percorsi inizialmente vuoti. Per SQLite di sviluppo si usa un DB nuovo; su una copia di un file SQLite preesistente, aggiungere una sola volta le colonne mancanti `guess_rounds.focus_cell INTEGER` e `guess_sessions.focus_path VARCHAR(2) NOT NULL DEFAULT ''` prima dell'avvio. Non cancellare il DB per aggiornare.

## Perché il browser non può svelare lo screenshot

L'API prende identità, modalità e round esclusivamente da [initData firmato da Telegram](https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app), con durata massima di un'ora. Alla scadenza si riapre il link. Controlla membership, onboarding, ban e, per la preparazione, privilegi admin e round pronto. Nessuna credenziale in URL o localStorage. La foto viene scaricata dal bot con limite di byte, pixel e tempo; si ricodificano nove JPEG separati fuori dall'event loop. Cache in memoria di massimo due schermate. Il giocatore riceve solo i riquadri autorizzati, mai file ID, originale, soluzione o alias. Non è una protezione contro persone che decidono di scambiarsi screenshot.

## Prova di prodotto

Preparare **tre screenshot autorizzati**, non tre ritagli equivalenti: (1) due piste in conflitto, HUD contro ambientazione; (2) due episodi della stessa saga distinguibili da un dettaglio ambientale; (3) nessun HUD, riconoscimento dalla direzione artistica. Verificare che il ritaglio iniziale si legga su telefono e non contenga il logo.

Due membri in orari diversi: aprire piste opposte, riaprire, verificare che ciascuno ritrovi la sua. Un secondo admin gioca dal link pubblico senza entrare nell'editor. Su telefono e Desktop controllare tema, tastiera del titolo e reveal. La prova vale se, dopo il reveal, emergono almeno due piste ragionate e qualcuno torna al secondo caso senza premi. Se tutti aprono sempre la stessa casella o il dettaglio è illeggibile, cambiare contenuto prima di aggiungere funzioni.

Smoke UI offline con Chrome/Edge e Node: `CHROME_BIN=/percorso/chrome node tests/browser/focus-smoke.mjs`. Non usa token, Telegram o OpenRouter.
