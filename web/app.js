"use strict";
/* E7 Twin — dashboard (agent 06). JS vanilla + uPlot vendorisé.
   Aucune constante de carte : tout vient de GET /api/board. */
(() => {
  const WINDOW_S = 60, THRESH_WARN = 70, THRESH_HOT = 85;
  const MAX_UART = 500, MAX_EVENTS = 300, SVG = document.getElementById("map");
  const $ = (id) => document.getElementById(id);

  const S = {
    board: null, status: { state: "stopped", cores: {}, images: {}, fake: true },
    sample: null, hist: {},            // hist[core] = {t:[], load:[], mips:[]}
    uart: {},                          // uart[core] = [lines]
    events: [], seen: new Set(),
    tab: "programs", pview: "examples", view: "map", core: null, sel: null, charts: {}, lastT: -1, profTimer: null,
  };

  // ---------- utilitaires ----------
  const el = (tag, attrs = {}, text) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (text !== undefined) e.textContent = text;
    return e;
  };
  const sv = (tag, attrs = {}, text) => {
    const e = document.createElementNS(SVG.namespaceURI, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (text !== undefined) e.textContent = text;
    return e;
  };
  const hex = (n) => "0x" + n.toString(16).toUpperCase().padStart(8, "0");
  const fmtB = (n) => n == null ? "—" : n >= 1048576 ? (n / 1048576).toFixed(2) + " Mio" : n >= 1024 ? (n / 1024).toFixed(1) + " kio" : n + " o";
  const lvl = (pct) => pct >= THRESH_HOT ? "hot" : pct >= THRESH_WARN ? "warn" : "ok";
  const clear = (n) => { while (n.firstChild) n.removeChild(n.firstChild); };
  const cssVar = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const showError = (msg) => { const b = $("error-banner"); b.textContent = msg; b.hidden = !msg; };

  async function api(path, opts) {
    let r;
    try { r = await fetch(path, opts); } catch (_) { throw new Error(T("err_network")); }
    let body = null;
    try { body = await r.json(); } catch (_) { /* corps vide */ }
    if (!r.ok) {
      const d = body && (body.detail || body.message);
      const fb = typeof d === "string" ? d : (r.status + " " + r.statusText);
      const err = new Error(body && body.code ? TC(body.code, body.params, fb) : fb); err.status = r.status; err.code = body && body.code; throw err;
    }
    return body;
  }


  // ---------- langue (FR par défaut, EN en option) ----------
  const I18N = {
    fr: {
      theme: "◐ Thème", theme_aria: "Basculer le thème clair/sombre", skip: "Aller au contenu",
      tab_programs: "Programmes", tab_build: "Compilation", sub_examples: "Exemples", sub_mine: "Mes programmes", mine_none: "Aucun programme : compilez un main.c dans Compilation ou importez un ELF dans Importer.", mine_compiled: "compilé", mine_imported: "importé", mine_edit: "Modifier", mine_delete: "Supprimer", mine_confirm: "Supprimer « {0} » ?", mine_added: "Ajouté à Mes programmes.", mine_view: "Voir dans Mes programmes", mine_loading: "Chargement…", tab_import: "Importer", tab_verify: "Vérification", tab_sim: "Simulation",
      sub_map: "Carte", sub_cores: "Cœurs", sub_memory: "Mémoire", sub_timeline: "Timeline", sub_npu: "NPU",
      ws_up: "connecté", ws_connecting: "connexion…", ws_down: "déconnecté — nouvelle tentative dans {0} s", 
      tab_tests: "Tests", tst_help: "Lancez le test ici sur le simulateur, puis le même programme sur la carte. La ligne SIG doit être identique.", tst_none: "Aucun test (exemples nommés parity_*).", tst_run: "Lancer sur le simulateur", tst_running: "Exécution… (jusqu'à 2 min)", tst_ok: "OK", tst_fail: "ÉCHEC", tst_score: "Score", tst_duration: "Durée", tst_copy: "Copier", tst_copied: "Copié", tst_uart: "Sortie UART", tst_board: "Sur la carte", tst_no_cmd: "Aucune commande disponible pour ce test.", tst_flash_note: "Le flash de la carte est fait par l'humain, jamais par l'outil.", tst_board_sig: "SIG relevée sur la carte", tst_same: "Identique", tst_diff: "Différent",
      start: "Démarrer", pause: "Pause", reset: "Réinitialiser",
      state_stopped: "arrêtée", state_running: "en marche", state_paused: "en pause", state_error: "erreur",
      ex_title: "Exemples", ex_intro: "Choisissez un exemple, vérifiez-le ou simulez-le.",
      ex_build: "Compiler", ex_building: "Compilation… (peut prendre une minute)", ex_build_all: "Compiler les exemples manquants ({0})", ex_progress: "{0}/{1} : {2}", ex_build_fail: "La compilation a échoué.", ex_build_err: "Erreur : {0}", ex_log: "Journal de compilation",
      ex_loading: "Chargement des exemples…", ex_none: "Aucun exemple disponible.",
      ex_built: "compilé", ex_notbuilt: "non compilé", ex_cores: "Cœurs", ex_verify: "Vérifier", ex_simulate: "Simuler",
      imp_elf_title: "Importer un ELF", imp_drop: "Glisse ton fichier .elf, .axf, .out ou .c ici, ou clique pour le choisir",
      imp_src_title: "Compiler un main.c", imp_core: "Cœur", imp_name: "Nom", imp_compile: "Compiler",
      imp_log: "Log de compilation", imp_uploading: "Envoi de « {0} »…", imp_compiling: "Compilation en cours…",
      imp_ok: "ELF prêt : {0}", imp_failed: "La compilation a échoué.", imp_err_line: "ligne {0}",
      imp_need_elf: "Choisissez un fichier .elf.", imp_empty_src: "Le code source est vide.",
      ver_title: "Vérification de compatibilité", ver_none: "Aucune vérification : utilisez « Vérifier » sur un exemple ou un fichier importé.",
      ver_running: "Vérification de « {0} »…", ver_verdict: "Verdict global", ver_report: "Ouvrir le rapport HTML",
      ver_rule: "Règle", ver_v: "Verdict", ver_measured: "Mesuré", ver_limit: "Limite", ver_expl: "Explication",
      ver_regions: "Occupation par région",
      sim_loading: "Chargement de « {0} » sur {1}…", sim_started: "Simulation démarrée.",
      cam_pick: "Image", booting: "démarrage…", cam_none: "(aucune)",
      adv_title: "Options avancées (contournements)", adv_warn: "Attention : ces options éloignent la simulation de la carte réelle.", adv_se: "Écho Secure Enclave (MHU)", adv_uart_tx: "UART TX direct, DMA non modélisé", adv_stub: "Neutraliser white_balance, VCVT FP16 non géré par Renode", adv_console: "UART console", cam_label: "Image caméra (.npy)", cam_ok: "Image « {0} » : {1}×{2}", cam_err: "Échec de l’envoi de l’image",
      err_action: "Action impossible", err_http: "Erreur", err_network: "Serveur injoignable.",
      disp_rot: "Pivoter 180°", disp_rot_note: "Orientation du panneau corrigée à l'affichage (vérifiée sur carte) ; le tampon brut du firmware est retourné.",
      live_source: "Source caméra", live_npy: "Image fixe (.npy)", live_screen: "Écran du PC", live_webcam: "Webcam du PC", live_fps: "Images/s", live_start: "Démarrer la capture", live_stop: "Arrêter", live_sent: "{0} images envoyées", live_wait: "Pas de simulation en cours : envoi en attente", live_ended: "Flux terminé", live_denied: "Capture refusée", live_err: "Erreur d'envoi",
      st1_title: "Ton programme", link_title: "Lier un fichier de mon projet", link_name_ph: "nom (facultatif)", link_btn: "Lier", link_help: "Colle le chemin du .axf/.elf ou du dossier de build ; le simulateur reprendra automatiquement la dernière version compilée, sans recopier.", linked_title: "Programmes liés", linked_none: "Aucun programme lié.", linked_missing: "fichier introuvable", linked_choose: "Choisir", linked_unlink: "Retirer le lien", linked_built: "dernière compilation", link_need: "Colle d'abord un chemin.", link_ok: "Lien créé : {0}", link_404: "Chemin introuvable : vérifie le chemin collé (fichier ou dossier de build).", link_422: "Aucun programme compilé trouvé dans ce dossier : as-tu lancé la compilation ?", link_409: "Ce nom est déjà pris : retire le lien existant ou choisis un autre nom.", up_422: "Ce fichier n'est pas un ELF valide.", imp_bad_ext: "Format non reconnu : utilise .elf, .axf, .out ou .c.", st2_title: "Réglages", st2_pick: "Programme : {0} · cœur {1}", st2_adv: "Voir / modifier les options avancées", st2_nopick: "Choisis ou importe un programme à l'étape 1.", preset_project: "Réglages du projet (e7twin.json)", preset_auto: "Firmware caméra AIDGE détecté : réglages appliqués", preset_none: "Réglages par défaut", st3_title: "Simuler", st3_go: "Simuler maintenant", orig_user: "réglages enregistrés", orig_project: "réglages du projet (e7twin.json)", orig_auto: "détection AIDGE", orig_none: "réglages par défaut", orig_manual: "modifiés à la main", opts_save_proj: "Enregistrer ces réglages dans le projet (e7twin.json)", opts_save_confirm: "Le fichier e7twin.json sera écrit dans le dossier du projet lié ; pense à le versionner avec git. Continuer ?", opts_saved: "Enregistré : {0}", opts_save_409: "Réservé aux programmes liés.", mine_linked: "lié", cam_img_err: "Image illisible", cam_img_422: "Image refusée par le serveur (taille ou format).",
      sub_display: "Écran", disp_note: "Émulation : image lue dans le framebuffer, sans timing DSI",
      disp_off: "Écran inactif — le firmware n'a pas encore programmé le contrôleur CDC200",
      disp_state: "{0}×{1} · format {2} · framebuffer {3} · {4} images/s",
      accel: "Accéléré", accel_tip: "Saute les périodes de veille : la simulation va bien plus vite que le temps réel, les animations défilent en accéléré",
      quit: "Quitter", quit_confirm: "Arrêter E7 Twin (simulation et serveur) ?",
      quit_done: "E7 Twin est arrêté. Vous pouvez fermer cet onglet.",
      npu_none: "Aucun rapport : lancez `e7twin npu <modele.tflite>`.",
      recap_npu_rate: "jobs/s virtuelle", recap_npu_ops: "ops en moyenne", recap_npu_worker: "temps de calcul sur le PC :", recap_npu_nodur: "Durée NPU non mesurée en émulation : les jobs sont simulés sur le PC, leur durée virtuelle n'est pas celle de la carte.", recap_npu_count: "{0} / {1} jobs terminés", recap_npu_run: "{0} en cours",
      recap_on: "activé", recap_off: "désactivé", recap_npu_none: "aucun job",
      tab_guide:"Guide", guide_soon:"bientôt disponible", guide_na:"Guide indisponible : le serveur ne propose pas encore /api/guide.", guide_toc:"Sommaire", guide_copy:"Copier", guide_copied:"Copié", guide_help:"Aide", wel_title:"Bienvenue dans E7 Twin", wel_1:"Importer : déposez votre programme (onglet Importer).", wel_2:"Simuler : lancez-le dans l'onglet Simulation.", wel_3:"Générer un récap : mettez en pause, puis « Générer un récap ».", wel_link:"Ouvrir le guide", wel_close:"Fermer", 
      map_grp_local: "Cœurs, NPU et TCM locales", map_grp_shared: "Mémoires partagées (vues de tous les cœurs)", not_run: "non exécuté", map_load: "charge {0} % · {1} MIPS", d_detail: "Détail", d_click: "Cliquer sur un cœur ou une mémoire.", d_core: "Cœur", d_type: "Type", d_freq: "Fréquence", yes: "oui", no: "non", d_exec: "Exécutable", d_noexec: "non (A32 non exécuté en v1)", d_npu: "NPU associé", d_load: "Charge", d_image: "Image", d_slot: "Slot ATOC", d_region: "Région", d_end: "Fin (exclue)", d_size: "Taille", d_visible: "Visible par", d_local: "Locale", d_local_yes: "oui (contenu propre à chaque cœur)", d_alias: "Alias de", d_static: "Statique", d_opencore: "Ouvrir l'onglet du cœur", wait_sample: "En attente du premier échantillon…", no_uart: "(aucune sortie UART)", prof_na: "Profil indisponible", kind_unmapped: "Accès non mappé", npu_reserved: "dont réserve pile/tas {0}", fail: "Échec", loading: "Chargement…", npu_failed: "Estimation échouée", unknown: "inconnue", n_lat: "Latence estimée", n_thr: "Débit estimé", n_cyc: "Cycles (avec attentes mémoire)", n_ops: "Opérateurs sur NPU", n_cpu: "Opérateurs en repli CPU", n_w: "Poids", npu_wreg: "poids en", npu_arena_aria: "Arena {0} % du budget", npu_over: "budget dépassé", sim_err: "Erreur de simulation", board_err: "Impossible de charger la carte", net: "réseau", guide_fr_only: "Guide disponible en français uniquement", 
      map_leg1: "Couleur = charge (cœurs) ou remplissage (mémoires) :", map_leg2: ". Les alias globaux des TCM (sram2…sram5) ne sont pas dessinés. Charge calculée avec CPI = 1 (approximation).", ch_load: "Charge (%) — 60 s glissantes", ch_mips: "MIPS — 60 s glissantes", ch_note: "MIPS et charge supposent CPI = 1 (approximation : la charge réelle est généralement plus élevée).", mem_by_region: "Mémoire par région", mem_note: "Barre pleine : statique (ELF). Barre claire : watermark pile/tas. Alerte au-delà de 85 %. Pour la MRAM et l'OSPI la taille est celle de la région complète (pas du slot ATOC).", tl_empty: "Aucun événement pour l'instant.", npu_note: "Estimation Vela, non mesurée sur carte.", 
      tab_recap: "Récap", recap_btn: "Générer un récap", recap_btn_tip: "Disponible quand la simulation est en pause",
      recap_ok: "Récap enregistré dans :", recap_open: "Ouvrir le récap", recap_409: "Impossible : chargez un programme et mettez la simulation en pause d'abord.",
      recap_err: "Échec du récap : {0}", recap_list: "Récaps enregistrés", recap_none: "Aucun récap : mettez une simulation en pause puis cliquez sur « Générer un récap ».",
      recap_prog: "Programme", recap_date: "Date", recap_dur: "Durée virtuelle", recap_open_row: "Ouvrir", recap_speed: "Vitesse", recap_at: "Instant (s)",
      recap_load: "Charge des cœurs (%)", recap_mem: "Mémoire : watermark (%)", recap_events: "Événements", recap_npu: "Jobs NPU", recap_screen: "Écran",
      recap_noframe: "Pas d'image d'écran enregistrée.", recap_nonpu: "Aucun job NPU.", recap_stack: "Pile (watermark)",
      recap_bilan: "Bilan", recap_k_bloquant: "Bloquant", recap_k_ameliorable: "Améliorable", recap_k_non_utilise: "Non utilisé", recap_noconst: "Rien à signaler.",
      recap_cores: "Cœurs", recap_memory: "Mémoire", recap_stackh: "Pile", recap_npuh: "NPU", recap_limits: "Limites de l'émulation",
      recap_npu_off: "NPU indisponible : {0}", recap_npu_jobs: "{0} job(s)", recap_load_mean: "charge moy.", recap_load_max: "max", recap_load_p95: "p95", recap_wfi: "veille moy.",
      recap_peak: "pic", recap_trunc: "Flux tronqués : {0}", recap_loading: "Chargement…",
    },
    en: {
      theme: "◐ Theme", theme_aria: "Toggle light/dark theme", skip: "Skip to content",
      tab_programs: "Programs", tab_build: "Build", sub_examples: "Examples", sub_mine: "My programs", mine_none: "No program yet: compile a main.c in Build or import an ELF in Import.", mine_compiled: "compiled", mine_imported: "imported", mine_edit: "Edit", mine_delete: "Delete", mine_confirm: "Delete “{0}”?", mine_added: "Added to My programs.", mine_view: "View in My programs", mine_loading: "Loading…", tab_import: "Import", tab_verify: "Check", tab_sim: "Simulation",
      sub_map: "Map", sub_cores: "Cores", sub_memory: "Memory", sub_timeline: "Timeline", sub_npu: "NPU",
      ws_up: "connected", ws_connecting: "connecting…", ws_down: "disconnected — retrying in {0} s", 
      tab_tests: "Tests", tst_help: "Run the test here on the simulator, then the same program on the board. The SIG line must be identical.", tst_none: "No test (examples named parity_*).", tst_run: "Run on the simulator", tst_running: "Running… (up to 2 min)", tst_ok: "OK", tst_fail: "FAIL", tst_score: "Score", tst_duration: "Duration", tst_copy: "Copy", tst_copied: "Copied", tst_uart: "UART output", tst_board: "On the board", tst_no_cmd: "No command available for this test.", tst_flash_note: "Flashing the board is done by a human, never by the tool.", tst_board_sig: "SIG read on the board", tst_same: "Identical", tst_diff: "Different",
      start: "Start", pause: "Pause", reset: "Reset",
      state_stopped: "stopped", state_running: "running", state_paused: "paused", state_error: "error",
      ex_title: "Examples", ex_intro: "Pick an example, check it or simulate it.",
      ex_build: "Build", ex_building: "Building… (may take a minute)", ex_build_all: "Build missing examples ({0})", ex_progress: "{0}/{1}: {2}", ex_build_fail: "The build failed.", ex_build_err: "Error: {0}", ex_log: "Build log",
      ex_loading: "Loading examples…", ex_none: "No example available.",
      ex_built: "built", ex_notbuilt: "not built", ex_cores: "Cores", ex_verify: "Check", ex_simulate: "Simulate",
      imp_elf_title: "Import an ELF", imp_drop: "Drop your .elf, .axf, .out or .c file here, or click to choose",
      imp_src_title: "Build a main.c", imp_core: "Core", imp_name: "Name", imp_compile: "Build",
      imp_log: "Build log", imp_uploading: "Uploading “{0}”…", imp_compiling: "Building…",
      imp_ok: "ELF ready: {0}", imp_failed: "The build failed.", imp_err_line: "line {0}",
      imp_need_elf: "Choose an .elf file.", imp_empty_src: "The source code is empty.",
      ver_title: "Compatibility check", ver_none: "No check yet: use “Check” on an example or an imported file.",
      ver_running: "Checking “{0}”…", ver_verdict: "Overall verdict", ver_report: "Open the HTML report",
      ver_rule: "Rule", ver_v: "Verdict", ver_measured: "Measured", ver_limit: "Limit", ver_expl: "Explanation",
      ver_regions: "Usage per region",
      sim_loading: "Loading “{0}” on {1}…", sim_started: "Simulation started.",
      cam_pick: "Image", booting: "starting…", cam_none: "(none)",
      adv_title: "Advanced options (workarounds)", adv_warn: "Warning: these options move the simulation away from the real board.", adv_se: "Secure Enclave echo (MHU)", adv_uart_tx: "Direct UART TX, DMA not modelled", adv_stub: "Neutralise white_balance, FP16 VCVT unsupported by Renode", adv_console: "Console UART", cam_label: "Camera image (.npy)", cam_ok: "Image “{0}”: {1}×{2}", cam_err: "Image upload failed",
      err_action: "Action failed", err_http: "Error", err_network: "Server unreachable.",
      disp_rot: "Rotate 180°", disp_rot_note: "Panel orientation corrected at display time (verified on the board); the firmware's raw buffer is upside down.",
      live_source: "Camera source", live_npy: "Fixed image (.npy)", live_screen: "PC screen", live_webcam: "PC webcam", live_fps: "Frames/s", live_start: "Start capture", live_stop: "Stop", live_sent: "{0} frames sent", live_wait: "No simulation running: sending on hold", live_ended: "Stream ended", live_denied: "Capture denied", live_err: "Send error",
      st1_title: "Your program", link_title: "Link a file from my project", link_name_ph: "name (optional)", link_btn: "Link", link_help: "Paste the path of the .axf/.elf or of the build folder; the simulator will automatically pick up the latest build, no copying.", linked_title: "Linked programs", linked_none: "No linked program.", linked_missing: "file not found", linked_choose: "Choose", linked_unlink: "Remove link", linked_built: "last build", link_need: "Paste a path first.", link_ok: "Linked: {0}", link_404: "Path not found: check the pasted path (file or build folder).", link_422: "No built program found in this folder: did you run the build?", link_409: "This name is already taken: remove the existing link or pick another name.", up_422: "This file is not a valid ELF.", imp_bad_ext: "Unrecognised format: use .elf, .axf, .out or .c.", st2_title: "Settings", st2_pick: "Program: {0} · core {1}", st2_adv: "View / edit the advanced options", st2_nopick: "Pick or import a program in step 1.", preset_project: "Project settings (e7twin.json)", preset_auto: "AIDGE camera firmware detected: settings applied", preset_none: "Default settings", st3_title: "Simulate", st3_go: "Simulate now", orig_user: "saved settings", orig_project: "project settings (e7twin.json)", orig_auto: "AIDGE detection", orig_none: "default settings", orig_manual: "edited by hand", opts_save_proj: "Save these settings in the project (e7twin.json)", opts_save_confirm: "The file e7twin.json will be written in the linked project's folder; remember to commit it with git. Continue?", opts_saved: "Saved: {0}", opts_save_409: "Only for linked programs.", mine_linked: "linked", cam_img_err: "Unreadable image", cam_img_422: "Image rejected by the server (size or format).",
      sub_display: "Display", disp_note: "Emulation: image read from the framebuffer, no DSI timing",
      disp_off: "Display inactive — the firmware has not programmed the CDC200 controller yet",
      disp_state: "{0}×{1} · format {2} · framebuffer {3} · {4} fps",
      accel: "Accelerated", accel_tip: "Skips idle periods: the simulation runs much faster than real time, animations play fast-forward",
      quit: "Quit", quit_confirm: "Stop E7 Twin (simulation and server)?",
      quit_done: "E7 Twin is stopped. You can close this tab.",
      npu_none: "No report: run `e7twin npu <model.tflite>`.",
      recap_npu_rate: "jobs per virtual s", recap_npu_ops: "ops on average", recap_npu_worker: "compute time on the PC:", recap_npu_nodur: "NPU duration is not measured in emulation: jobs run on the PC, their virtual duration is not the board's.", recap_npu_count: "{0} / {1} jobs done", recap_npu_run: "{0} running",
      recap_on: "enabled", recap_off: "disabled", recap_npu_none: "no job",
      tab_guide:"Guide", guide_soon:"coming soon", guide_na:"Guide unavailable: the server does not provide /api/guide yet.", guide_toc:"Contents", guide_copy:"Copy", guide_copied:"Copied", guide_help:"Help", wel_title:"Welcome to E7 Twin", wel_1:"Import: drop your program (Import tab).", wel_2:"Simulate: run it in the Simulation tab.", wel_3:"Generate a recap: pause, then « Generate recap ».", wel_link:"Open the guide", wel_close:"Close", 
      map_grp_local: "Cores, NPUs and local TCMs", map_grp_shared: "Shared memories (seen by all cores)", not_run: "not executed", map_load: "load {0} % · {1} MIPS", d_detail: "Details", d_click: "Click a core or a memory.", d_core: "Core", d_type: "Type", d_freq: "Frequency", yes: "yes", no: "no", d_exec: "Executable", d_noexec: "no (A32 not executed in v1)", d_npu: "Linked NPU", d_load: "Load", d_image: "Image", d_slot: "ATOC slot", d_region: "Region", d_end: "End (exclusive)", d_size: "Size", d_visible: "Visible to", d_local: "Local", d_local_yes: "yes (own content per core)", d_alias: "Alias of", d_static: "Static", d_opencore: "Open the core tab", wait_sample: "Waiting for the first sample…", no_uart: "(no UART output)", prof_na: "Profile unavailable", kind_unmapped: "Unmapped access", npu_reserved: "of which stack/heap reserve {0}", fail: "Failed", loading: "Loading…", npu_failed: "Estimate failed", unknown: "unknown", n_lat: "Estimated latency", n_thr: "Estimated throughput", n_cyc: "Cycles (with memory waits)", n_ops: "Operators on NPU", n_cpu: "Operators falling back to CPU", n_w: "Weights", npu_wreg: "weights in", npu_arena_aria: "Arena {0} % of budget", npu_over: "budget exceeded", sim_err: "Simulation error", board_err: "Cannot load the board", net: "network", guide_fr_only: "Guide available in French only", 
      map_leg1: "Colour = load (cores) or fill level (memories):", map_leg2: ". Global TCM aliases (sram2…sram5) are not drawn. Load computed with CPI = 1 (approximation).", ch_load: "Load (%) — last 60 s", ch_mips: "MIPS — last 60 s", ch_note: "MIPS and load assume CPI = 1 (approximation: the real load is usually higher).", mem_by_region: "Memory by region", mem_note: "Solid bar: static (ELF). Light bar: stack/heap watermark. Alert above 85 %. For MRAM and OSPI the size is that of the whole region (not the ATOC slot).", tl_empty: "No event yet.", npu_note: "Vela estimate, not measured on the board.", 
      tab_recap: "Recap", recap_btn: "Generate recap", recap_btn_tip: "Available when the simulation is paused",
      recap_ok: "Recap saved to", recap_open: "Open recap", recap_409: "Not possible: load a program and pause the simulation first.",
      recap_err: "Recap failed: {0}", recap_list: "Saved recaps", recap_none: "No recap yet: pause a simulation, then click “Generate recap”.",
      recap_prog: "Program", recap_date: "Date", recap_dur: "Virtual duration", recap_open_row: "Open", recap_speed: "Speed", recap_at: "Time (s)",
      recap_load: "Core load (%)", recap_mem: "Memory: watermark (%)", recap_events: "Events", recap_npu: "NPU jobs", recap_screen: "Screen",
      recap_noframe: "No screen frame recorded.", recap_nonpu: "No NPU job.", recap_stack: "Stack (watermark)",
      recap_bilan: "Summary", recap_k_bloquant: "Blocking", recap_k_ameliorable: "Improvable", recap_k_non_utilise: "Unused", recap_noconst: "Nothing to report.",
      recap_cores: "Cores", recap_memory: "Memory", recap_stackh: "Stack", recap_npuh: "NPU", recap_limits: "Emulation limits",
      recap_npu_off: "NPU unavailable: {0}", recap_npu_jobs: "{0} job(s)", recap_load_mean: "mean load", recap_load_max: "max", recap_load_p95: "p95", recap_wfi: "mean idle",
      recap_peak: "peak", recap_trunc: "Truncated streams: {0}", recap_loading: "Loading…",
    },
    zh: {
      theme: "◐ 主题", theme_aria: "切换浅色/深色主题", skip: "跳到内容",
      tab_programs: "程序", tab_build: "编译", sub_examples: "示例", sub_mine: "我的程序", mine_none: "暂无程序：请在“编译”中编译 main.c，或在“导入”中导入 ELF。", mine_compiled: "已编译", mine_imported: "已导入", mine_edit: "编辑", mine_delete: "删除", mine_confirm: "删除“{0}”？", mine_added: "已添加到“我的程序”。", mine_view: "在“我的程序”中查看", mine_loading: "加载中…", tab_import: "导入", tab_verify: "检查", tab_sim: "仿真",
      sub_map: "总览", sub_cores: "核心", sub_memory: "内存", sub_timeline: "时间线", sub_npu: "NPU",
      ws_up: "已连接", ws_connecting: "正在连接…", ws_down: "已断开——{0} 秒后重试", 
      tab_tests: "测试", tst_help: "先在仿真器上运行测试，再在开发板上运行同一程序。SIG 行必须一致。", tst_none: "没有测试（名称为 parity_* 的示例）。", tst_run: "在仿真器上运行", tst_running: "正在运行…（最长 2 分钟）", tst_ok: "通过", tst_fail: "失败", tst_score: "得分", tst_duration: "耗时", tst_copy: "复制", tst_copied: "已复制", tst_uart: "UART 输出", tst_board: "在开发板上", tst_no_cmd: "此测试没有可用的命令。", tst_flash_note: "烧录开发板由人工完成，工具绝不会自动烧录。", tst_board_sig: "开发板上读到的 SIG", tst_same: "一致", tst_diff: "不一致",
      start: "开始", pause: "暂停", reset: "复位",
      state_stopped: "已停止", state_running: "运行中", state_paused: "已暂停", state_error: "错误",
      ex_title: "示例", ex_intro: "选择一个示例，进行检查或仿真。",
      ex_build: "编译", ex_building: "正在编译…（可能需要一分钟）", ex_build_all: "编译缺失的示例（{0}）", ex_progress: "{0}/{1}：{2}", ex_build_fail: "编译失败。", ex_build_err: "错误：{0}", ex_log: "编译日志",
      ex_loading: "正在加载示例…", ex_none: "没有可用的示例。",
      ex_built: "已编译", ex_notbuilt: "未编译", ex_cores: "核心", ex_verify: "检查", ex_simulate: "仿真",
      imp_elf_title: "导入 ELF", imp_drop: "将 .elf、.axf、.out 或 .c 文件拖到此处，或点击选择",
      imp_src_title: "编译 main.c", imp_core: "核心", imp_name: "名称", imp_compile: "编译",
      imp_log: "编译日志", imp_uploading: "正在上传“{0}”…", imp_compiling: "正在编译…",
      imp_ok: "ELF 已就绪：{0}", imp_failed: "编译失败。", imp_err_line: "第 {0} 行",
      imp_need_elf: "请选择一个 .elf 文件。", imp_empty_src: "源代码为空。",
      ver_title: "兼容性检查", ver_none: "尚未检查：请对示例或已导入的文件点击“检查”。",
      ver_running: "正在检查“{0}”…", ver_verdict: "总体结论", ver_report: "打开 HTML 报告",
      ver_rule: "规则", ver_v: "结论", ver_measured: "实测值", ver_limit: "限制", ver_expl: "说明",
      ver_regions: "各区域占用情况",
      sim_loading: "正在将“{0}”加载到 {1}…", sim_started: "仿真已开始。",
      cam_pick: "图像", booting: "启动中…", cam_none: "（无）",
      adv_title: "高级选项（变通方案）", adv_warn: "注意：这些选项会使仿真偏离真实开发板。", adv_se: "Secure Enclave 回显 (MHU)", adv_uart_tx: "直接 UART TX，不模拟 DMA", adv_stub: "禁用 white_balance（Renode 不支持 FP16 VCVT）", adv_console: "控制台 UART", cam_label: "相机图像 (.npy)", cam_ok: "图像“{0}”：{1}×{2}", cam_err: "图像上传失败",
      err_action: "操作失败", err_http: "错误", err_network: "无法连接服务器。",
      disp_rot: "旋转 180°", disp_rot_note: "显示时已校正面板方向（已在开发板上验证）；固件的原始缓冲区是倒置的。",
      live_source: "摄像头来源", live_npy: "固定图像 (.npy)", live_screen: "电脑屏幕", live_webcam: "电脑摄像头", live_fps: "帧/秒", live_start: "开始捕获", live_stop: "停止", live_sent: "已发送 {0} 帧", live_wait: "没有正在运行的仿真：发送暂停", live_ended: "视频流已结束", live_denied: "捕获被拒绝", live_err: "发送错误",
      st1_title: "你的程序", link_title: "链接我项目中的文件", link_name_ph: "名称（可选）", link_btn: "链接", link_help: "粘贴 .axf/.elf 或构建文件夹的路径；模拟器会自动使用最新编译的版本，无需复制。", linked_title: "已链接的程序", linked_none: "没有已链接的程序。", linked_missing: "找不到文件", linked_choose: "选择", linked_unlink: "移除链接", linked_built: "最近编译", link_need: "请先粘贴路径。", link_ok: "已链接：{0}", link_404: "找不到路径：请检查粘贴的路径（文件或构建文件夹）。", link_422: "此文件夹中没有已编译的程序：是否已运行编译？", link_409: "该名称已被占用：请移除现有链接或换一个名称。", up_422: "该文件不是有效的 ELF。", imp_bad_ext: "无法识别的格式：请使用 .elf、.axf、.out 或 .c。", st2_title: "设置", st2_pick: "程序：{0} · 核心 {1}", st2_adv: "查看 / 修改高级选项", st2_nopick: "请在第 1 步选择或导入程序。", preset_project: "项目设置 (e7twin.json)", preset_auto: "检测到 AIDGE 摄像头固件：已应用设置", preset_none: "默认设置", st3_title: "仿真", st3_go: "立即仿真", orig_user: "已保存的设置", orig_project: "项目设置 (e7twin.json)", orig_auto: "AIDGE 检测", orig_none: "默认设置", orig_manual: "手动修改", opts_save_proj: "将这些设置保存到项目 (e7twin.json)", opts_save_confirm: "e7twin.json 将写入已链接项目的文件夹；请记得用 git 提交。是否继续？", opts_saved: "已保存：{0}", opts_save_409: "仅限已链接的程序。", mine_linked: "已链接", cam_img_err: "无法读取图像", cam_img_422: "服务器拒绝了该图像（尺寸或格式）。",
      sub_display: "显示屏", disp_note: "仿真：从帧缓冲区读取图像，不含 DSI 时序",
      disp_off: "显示屏未启用——固件尚未配置 CDC200 控制器",
      disp_state: "{0}×{1} · 格式 {2} · 帧缓冲区 {3} · {4} 帧/秒",
      accel: "加速", accel_tip: "跳过空闲等待：仿真速度远快于实时，动画会快进播放",
      quit: "退出", quit_confirm: "停止 E7 Twin（仿真和服务器）？",
      quit_done: "E7 Twin 已停止。您可以关闭此标签页。",
      npu_none: "暂无报告：请运行 `e7twin npu <model.tflite>`。",
      recap_npu_rate: "任务/虚拟秒", recap_npu_ops: "平均运算数", recap_npu_worker: "PC 上的计算时间：", recap_npu_nodur: "仿真中未测量 NPU 时长：任务在 PC 上运行，其虚拟时长不代表开发板。", recap_npu_count: "已完成 {0} / {1} 个任务", recap_npu_run: "{0} 个运行中",
      recap_on: "已启用", recap_off: "已禁用", recap_npu_none: "无任务",
      tab_guide:"指南", guide_soon:"即将推出", guide_na:"指南不可用：服务器尚未提供 /api/guide。", guide_toc:"目录", guide_copy:"复制", guide_copied:"已复制", guide_help:"帮助", wel_title:"欢迎使用 E7 Twin", wel_1:"导入：在“导入”页拖入程序。", wel_2:"仿真：在“仿真”页运行。", wel_3:"生成回顾：暂停后点击“生成回顾”。", wel_link:"打开指南", wel_close:"关闭", 
      map_grp_local: "内核、NPU 与本地 TCM", map_grp_shared: "共享内存（所有内核可见）", not_run: "未执行", map_load: "负载 {0} % · {1} MIPS", d_detail: "详情", d_click: "点击内核或内存。", d_core: "内核", d_type: "类型", d_freq: "频率", yes: "是", no: "否", d_exec: "可执行", d_noexec: "否（v1 不执行 A32）", d_npu: "关联 NPU", d_load: "负载", d_image: "镜像", d_slot: "ATOC 槽", d_region: "区域", d_end: "结束（不含）", d_size: "大小", d_visible: "可见于", d_local: "本地", d_local_yes: "是（每个内核各自内容）", d_alias: "别名于", d_static: "静态", d_opencore: "打开内核页", wait_sample: "等待第一个采样…", no_uart: "（无 UART 输出）", prof_na: "性能分析不可用", kind_unmapped: "未映射访问", npu_reserved: "其中栈/堆保留 {0}", fail: "失败", loading: "加载中…", npu_failed: "估算失败", unknown: "未知", n_lat: "估计延迟", n_thr: "估计吞吐", n_cyc: "周期（含内存等待）", n_ops: "NPU 上的算子", n_cpu: "回退到 CPU 的算子", n_w: "权重", npu_wreg: "权重位于", npu_arena_aria: "Arena 占预算 {0} %", npu_over: "超出预算", sim_err: "仿真错误", board_err: "无法加载开发板", net: "网络", guide_fr_only: "指南仅提供法语版", 
      map_leg1: "颜色 = 负载（内核）或占用率（内存）：", map_leg2: "。TCM 的全局别名（sram2…sram5）未绘制。负载按 CPI = 1 计算（近似）。", ch_load: "负载 (%) — 最近 60 秒", ch_mips: "MIPS — 最近 60 秒", ch_note: "MIPS 与负载假定 CPI = 1（近似：实际负载通常更高）。", mem_by_region: "按区域的内存", mem_note: "实心条：静态（ELF）。浅色条：栈/堆水位。超过 85 % 告警。MRAM 与 OSPI 的大小为整个区域（非 ATOC 槽）。", tl_empty: "暂无事件。", npu_note: "Vela 估算，未在开发板上实测。", 
      tab_recap: "回顾", recap_btn: "生成回顾", recap_btn_tip: "仿真暂停时可用", recap_ok: "回顾已保存到：", recap_open: "打开回顾",
      recap_409: "无法生成：请先加载程序并暂停仿真。", recap_err: "回顾失败：{0}", recap_list: "已保存的回顾", recap_none: "暂无回顾。",
      recap_prog: "程序", recap_date: "日期", recap_dur: "虚拟时长", recap_open_row: "打开", recap_speed: "速度", recap_at: "时刻 (s)",
      recap_load: "内核负载 (%)", recap_mem: "内存水位 (%)", recap_events: "事件", recap_npu: "NPU 任务", recap_screen: "显示屏",
      recap_noframe: "无屏幕截图。", recap_nonpu: "无 NPU 任务。", recap_stack: "栈（水位）", recap_bilan: "总结",
      recap_k_bloquant: "阻塞", recap_k_ameliorable: "可改进", recap_k_non_utilise: "未使用", recap_noconst: "无需报告。",
      recap_cores: "内核", recap_memory: "内存", recap_stackh: "栈", recap_npuh: "NPU", recap_limits: "仿真局限",
      recap_npu_off: "NPU 不可用：{0}", recap_npu_jobs: "{0} 个任务", recap_load_mean: "平均负载", recap_load_max: "最大", recap_load_p95: "p95", recap_wfi: "平均空闲",
      recap_peak: "峰值", recap_trunc: "已截断的数据流：{0}", recap_loading: "加载中…",
    },
  };

  let wsState = null;
  let LANG = "fr";
  try { const l = localStorage.getItem("e7twin-lang"); if (l && I18N[l]) LANG = l; else { const n = (navigator.language || "fr").toLowerCase(); LANG = n.startsWith("zh") ? "zh" : n.startsWith("en") ? "en" : "fr"; } } catch (_) { /* ignoré */ }
  const LOCALE = { fr: "fr-FR", en: "en-GB", zh: "zh-CN" };
  const T = (k, fb) => { const v = I18N[LANG][k]; return v === undefined ? (fb === undefined ? k : fb) : v; };
  const TF = (k, ...a) => T(k).replace(/\{(\d+)\}/g, (_, i) => a[+i]);
  // catalogue serveur (/api/i18n) : gabarits {param}, {param!r} = valeur entre apostrophes
  let CAT = {};
  const TC = (code, params, fb) => {
    const tpl = code && CAT[code]; if (tpl === undefined) return fb === undefined ? (code || "") : fb;
    return String(tpl).replace(/\{(\w+)(!r)?(?::([^}]*))?\}/g, (m, k, r, spec) => {
      const v = params && params[k]; if (v === undefined || v === null) return m;
      const f = spec && /^\.(\d+)f$/.exec(spec);
      return r ? "'" + v + "'" : (f && typeof v === "number" ? v.toFixed(+f[1]) : String(v));
    });
  };
  async function loadCatalog() {
    try { const r = await fetch("/api/i18n?lang=" + LANG); const b = await r.json(); CAT = (b.catalog && b.catalog[LANG]) || {}; } catch (_) { CAT = {}; }
  }
  const evText = (e) => TC(e.code, e.params, e.detail || "");
  function applyLang() {
    document.documentElement.lang = LANG === "zh" ? "zh-CN" : LANG;
    document.querySelectorAll("[data-i18n]").forEach((n) => { n.textContent = T(n.dataset.i18n, n.textContent); });
    document.querySelectorAll("[data-i18n-ph]").forEach((n) => n.setAttribute("placeholder", T(n.dataset.i18nPh)));
    document.querySelectorAll("[data-i18n-aria]").forEach((n) => n.setAttribute("aria-label", T(n.dataset.i18nAria)));
    document.querySelectorAll("[data-i18n-title]").forEach((n) => n.setAttribute("title", T(n.dataset.i18nTitle)));
    $("btn-lang").value = LANG;
    if (typeof LIVE !== "undefined") { if (LIVE.msg) liveMsg(LIVE.msg[0], ...LIVE.msg[1]); if (LIVE.stream || LIVE.sent) liveCount(); }
    applyStatus({});
    if (wsState) setWs(wsState.kind, wsState.key, ...wsState.args);
    if (S.tab === "programs") { renderExamples(); renderMine(); }
    if (S.tab === "import") { renderLinked(); renderStep2(); }
    if (S.optsOrigin) setOrigin(S.optsOrigin);
    if (S.tab === "tests") renderTests();
    if (S.tab === "recap") { loadRecaps(); if (REC.data) { recapBilan(); recapRender(); } }
    if (S.lastReport) { clear($("ver-report")); renderVerify(S.lastReport); }
  }
  $("btn-lang").addEventListener("change", () => {
    LANG = I18N[$("btn-lang").value] ? $("btn-lang").value : "fr";
    try { localStorage.setItem("e7twin-lang", LANG); } catch (_) { /* ignoré */ }
    loadCatalog().then(() => { applyLang(); if (S.events) renderTimeline(); if (GUIDE.id) openGuide(GUIDE.id); });
  });

  // ---------- thème ----------
  function applyTheme(t) {
    if (t) document.documentElement.setAttribute("data-theme", t);
    else document.documentElement.removeAttribute("data-theme");
    destroyCharts();
    if (S.view === "cores") renderCoresView();
  }
  function isDark() {
    const t = document.documentElement.getAttribute("data-theme");
    return t ? t === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
  }
  $("btn-theme").addEventListener("click", () => {
    const next = isDark() ? "light" : "dark";
    try { localStorage.setItem("e7twin-theme", next); } catch (_) { /* stockage indisponible */ }
    applyTheme(next);
  });
  try { const t = localStorage.getItem("e7twin-theme"); if (t) document.documentElement.setAttribute("data-theme", t); } catch (_) { /* ignoré */ }

  // ---------- navigation ----------
  function showTab(t) {
    S.tab = t;
    document.querySelectorAll("#nav-top [role=tab]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === t)));
    document.querySelectorAll("main > section").forEach((s) => { s.hidden = s.id !== "view-" + t; });
    if (t === "programs") showPview(S.pview);
    if (t === "tests") loadTests();
    if (t === "import") loadMine();
    if (t === "recap") loadRecaps(); else recapStop();
    if (t === "guide") loadGuide();
    if (t === "sim") showView(S.view); else stopProfile();
  }
  const ROT_KEY = "e7twin-display-rot";   // défaut : pivoté (orientation constatée sur la carte réelle)
  function applyRot() {
    const on = $("display-rot").checked;
    $("display-img").classList.toggle("rot180", on);
    try { localStorage.setItem(ROT_KEY, on ? "1" : "0"); } catch (_) { /* ignoré */ }
  }
  { let v = null; try { v = localStorage.getItem(ROT_KEY); } catch (_) { /* ignoré */ }
    $("display-rot").checked = v !== "0"; $("display-rot").addEventListener("change", applyRot); applyRot(); }
  let dispOn = false, dispInfo = null, dispFrames = 0, dispT0 = 0, dispFps = 0;
  function renderDisplayState() {
    const st = $("display-state"); if (!st) return;
    if (!dispInfo || !dispInfo.enabled) { st.textContent = T("disp_off"); return; }
    st.textContent = TF("disp_state", dispInfo.width, dispInfo.height, dispInfo.format,
      "0x" + Number(dispInfo.address).toString(16).toUpperCase(), dispFps.toFixed(1));
  }
  async function pollDisplayInfo() {
    try { const r = await fetch("/api/display"); dispInfo = r.ok ? await r.json() : null; } catch (_) { dispInfo = null; }
    const img = $("display-img");
    if (img && dispInfo && dispInfo.width) img.parentElement.style.aspectRatio = dispInfo.width + " / " + dispInfo.height;
    renderDisplayState();
  }
  function nextFrame() {
    if (!dispOn) return;
    const img = $("display-img");
    const again = () => { if (dispOn) setTimeout(nextFrame, 200); };
    img.onload = () => {
      dispFrames++; const now = performance.now();
      if (now - dispT0 >= 1000) { dispFps = dispFrames * 1000 / (now - dispT0); dispFrames = 0; dispT0 = now; renderDisplayState(); }
      img.hidden = false; again();
    };
    img.onerror = () => { img.hidden = true; dispFps = 0; again(); };
    img.src = "/api/display.png?t=" + Date.now();
  }
  function startDisplay() {
    if (dispOn) return;
    dispOn = true; dispFrames = 0; dispT0 = performance.now(); dispFps = 0;
    pollDisplayInfo(); S.dispTimer = setInterval(pollDisplayInfo, 2000); nextFrame();
  }
  function stopDisplay() { dispOn = false; clearInterval(S.dispTimer); }
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) stopDisplay(); else if (S.tab === "sim" && S.view === "display") startDisplay();
  });
  function showPview(v) {
    S.pview = v;
    if (S.tab !== "programs") { showTab("programs"); return; }
    document.querySelectorAll("#nav-prog [role=tab]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.pview === v)));
    document.querySelectorAll("#view-programs > section.sub").forEach((x) => { x.hidden = x.id !== "view-" + v; });
    if (v === "examples") loadExamples(); else loadMine();
  }
  document.querySelectorAll("#nav-prog [role=tab]").forEach((b) => b.addEventListener("click", () => showPview(b.dataset.pview)));
  function showView(v) {                 // sous-vue de l'onglet Simulation
    S.view = v;
    if (S.tab !== "sim") { showTab("sim"); return; }
    document.querySelectorAll("#nav-sub [role=tab]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.view === v)));
    document.querySelectorAll("#view-sim > section.sub").forEach((s) => { s.hidden = s.id !== "view-" + v; });
    if (v === "cores") renderCoresView();
    if (v === "memory") renderMemory();
    if (v === "npu") loadNpuList();
    if (v === "display") startDisplay(); else stopDisplay();
    if (v !== "cores") stopProfile();
  }
  document.querySelectorAll("#nav-top [role=tab]").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
  document.querySelectorAll("#nav-sub [role=tab]").forEach((b) => b.addEventListener("click", () => showView(b.dataset.view)));

  // ---------- contrôle ----------
  async function simAction(a) {
    try { applyStatus(await api("/api/sim/" + a, { method: "POST" })); showError(""); }
    catch (e) { showError(T("err_action") + " « " + a + " » : " + e.message); }
  }
  $("btn-start").addEventListener("click", () => simAction("start"));
  $("btn-pause").addEventListener("click", () => simAction("pause"));
  $("btn-reset").addEventListener("click", () => simAction("reset"));

    function applyStatus(st) {
    S.status = Object.assign({}, S.status, st);
    const s = S.status.state;
    const b = $("sim-state");
    b.textContent = T("state_" + s, s);
    b.className = "badge state-" + s;
    $("sim-fake").hidden = !S.status.fake;
    const ck = $("chk-accel");
    ck.checked = !!S.status.accelerated;
    ck.disabled = !Object.keys(S.status.images || {}).length;
    $("btn-start").disabled = s === "running";
    $("btn-pause").disabled = s !== "running";
    $("btn-recap").disabled = s !== "paused";
    if (s === "error" && st.message) showError(T("sim_err") + " : " + TC(st.code, st.params, st.message));
    if (s === "stopped" && st.t_virtual_s === 0) resetHistory();
    renderMap();
  }

  $("chk-accel").addEventListener("change", async (e) => {
    const ck = e.target, want = ck.checked;
    try { applyStatus(await api("/api/sim/speed", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ accelerated: want }) })); showError(""); }
    catch (err) { ck.checked = !want; showError(T("err_action") + " : " + err.message); }
  });

  // ---------- WebSocket ----------
  let ws = null, retry = 0, quitting = false;
  function setWs(kind, key, ...args) {
    wsState = { kind, key, args };
    $("ws-ind").className = "ws ws-" + kind;
    $("ws-text").textContent = TF(key, ...args);
  }
  function connect() {
    setWs("conn", "ws_connecting");
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    ws = new WebSocket(proto + "//" + location.host + "/ws");
    ws.onopen = () => { retry = 0; setWs("up", "ws_up"); };
    ws.onmessage = (ev) => { try { onMessage(JSON.parse(ev.data)); } catch (e) { console.error(e); } };
    ws.onclose = () => {
      if (quitting) return;
      const delay = Math.min(10000, 500 * 2 ** retry++);
      setWs("down", "ws_down", Math.ceil(delay / 1000));
      setTimeout(connect, delay);
    };
    ws.onerror = () => { try { ws.close(); } catch (_) { /* déjà fermé */ } };
  }

  $("btn-quit").addEventListener("click", async () => {
    if (!confirm(T("quit_confirm"))) return;
    try { await fetch("/api/shutdown", { method: "POST" }); } catch (_) { /* serveur déjà arrêté */ }
    quitting = true;
    try { ws && ws.close(); } catch (_) { /* déjà fermé */ }
    document.body.textContent = "";
    const p = document.createElement("p");
    p.style.cssText = "font:1.2rem sans-serif;text-align:center;margin:20vh 1rem";
    p.textContent = T("quit_done");
    document.body.appendChild(p);
    window.close();
  });

  function onMessage(m) {
    switch (m.type) {
      case "sample": onSample(m.data); break;
      case "uart": onUart(m); break;
      case "event": addEvent(m.data); break;
      case "status": applyStatus(m); break;
    }
  }

  // ---------- historiques ----------
  function resetHistory() {
    S.booted = {}; S.streak = {}; S.tBase = null;
    S.hist = {}; S.uart = {}; S.events = []; S.seen = new Set(); S.lastT = -1;
    renderUart(); renderTimeline();
  }
  function onSample(d) {
    if (d.t_virtual_s < S.lastT) resetHistory();   // reset côté serveur
    S.sample = d;
    // « démarrage… » (cf. renderMap) : un cœur chargé l'affiche tant que (1) il n'a pas eu de charge SOUTENUE
    // (>= 3 échantillons consécutifs > 5 % ; un bref pic au boot ne compte pas) ET (2) il s'est écoulé < 5 s de
    // temps virtuel depuis le start/reset (garde-fou pour les firmwares légitimement en WFI).
    // S.booted[id] reste vrai jusqu'au prochain reset/rechargement ; S.tBase = temps virtuel du 1er échantillon.
    S.booted = S.booted || {}; S.streak = S.streak || {};
    if (S.tBase == null) S.tBase = d.t_virtual_s;
    for (const [id, c] of Object.entries(d.cores)) {
      S.streak[id] = c && c.load_pct > 5 ? (S.streak[id] || 0) + 1 : 0;
      if (S.streak[id] >= 3) S.booted[id] = true;
    }
    $("sim-time").textContent = "t = " + d.t_virtual_s.toFixed(1) + " s";
    if (d.t_virtual_s > S.lastT) {                 // le temps n'avance pas en pause
      S.lastT = d.t_virtual_s;
      for (const [id, c] of Object.entries(d.cores)) {
        const h = S.hist[id] || (S.hist[id] = { t: [], load: [], mips: [] });
        h.t.push(d.t_virtual_s); h.load.push(c.load_pct); h.mips.push(c.mips);
        while (h.t.length > 2 && h.t[0] < d.t_virtual_s - WINDOW_S - 1) { h.t.shift(); h.load.shift(); h.mips.shift(); }
      }
    }
    (d.events || []).forEach(addEvent);
    renderMap();
    if (S.view === "cores") updateCharts();
    if (S.view === "memory") renderMemory();
  }
  function onUart(m) {
    const a = S.uart[m.core] || (S.uart[m.core] = []);
    a.push({ t: m.t, text: m.text });
    if (a.length > MAX_UART) a.shift();
    if (S.view === "cores" && S.core === m.core) renderUart();
  }
  function addEvent(e) {
    const k = [e.t, e.kind, e.core, e.detail].join("|");
    if (S.seen.has(k)) return;
    S.seen.add(k);
    if (e.kind === "uart") return;
    S.events.unshift(e);
    if (S.events.length > MAX_EVENTS) { const r = S.events.pop(); S.seen.delete([r.t, r.kind, r.core, r.detail].join("|")); }
    if (S.view === "timeline") renderTimeline();
  }

  // ---------- carte (SVG généré depuis /api/board) ----------
  const mapNodes = {};   // id -> {g, fill, label, kind, w}
  function memPct(name) {
    const m = S.sample && S.sample.memory[name];
    if (!m || !m.size) return null;
    return 100 * (m.watermark_bytes != null ? m.watermark_bytes : m.static_bytes) / m.size;
  }
  function node(parent, id, kind, x, y, w, h, title, sub, onClick, disabled) {
    const g = sv("g", { class: "node" + (disabled ? " disabled" : ""), transform: `translate(${x},${y})`,
      role: "button", tabindex: disabled ? "-1" : "0", "aria-label": title });
    g.appendChild(sv("rect", { class: "box", width: w, height: h, rx: 6 }));
    const fill = sv("rect", { class: "fill", x: 0, y: h - 7, width: 0, height: 7, rx: 3 });
    g.appendChild(fill);
    g.appendChild(sv("text", { x: 8, y: 17 }, title));
    const label = sv("text", { class: "sub", x: 8, y: 32 }, sub);
    g.appendChild(label);
    const act = () => onClick();
    g.addEventListener("click", act);
    g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); act(); } });
    parent.appendChild(g);
    mapNodes[id] = { g, fill, label, kind, w, h, disabled, base: sub };
    return g;
  }
  function buildMap() {
    const b = S.board;
    clear(SVG);
    for (const k of Object.keys(mapNodes)) delete mapNodes[k];
    const nCores = b.cores.length, gap = 16, pad = 10;
    const cw = Math.floor((960 - 2 * pad - gap * (nCores - 1)) / nCores);
    let y = 8;
    SVG.appendChild(sv("text", { class: "grp", x: pad, y: y + 10 }, T("map_grp_local")));
    y += 18;
    const rowCore = y, rowNpu = y + 76, rowTcm = y + 140;
    let maxY = rowTcm;
    b.cores.forEach((c, i) => {
      const x = pad + i * (cw + gap);
      const sub = `${c.type} · ${Math.round(c.freq_hz / 1e6)} MHz` + (c.mve ? " · MVE" : "");
      node(SVG, "core:" + c.id, "core", x, rowCore, cw, 56, c.id.toUpperCase().replace("_", "-"), sub,
        () => select("core", c.id), !c.executable);
      if (c.npu) {
        SVG.insertBefore(sv("line", { class: "link", x1: x + cw / 2, y1: rowCore + 56, x2: x + cw / 2, y2: rowNpu }), SVG.firstChild);
        node(SVG, "npu:" + c.id, "npu", x + 10, rowNpu, cw - 20, 44, c.npu, TC("label.npu_of", { core: c.id }, "NPU de " + c.id), () => select("npu", c.id), false);
      }
      const tcms = b.memories.filter((m) => m.local && m.visible_to.length === 1 && m.visible_to[0] === c.id);
      tcms.forEach((m, j) => {
        const yy = rowTcm + j * 50;
        node(SVG, "mem:" + m.name, "mem", x + 10, yy, cw - 20, 42, m.name, fmtB(m.size), () => select("mem", m.name), false);
        maxY = Math.max(maxY, yy + 42);
      });
    });
    y = maxY + 20;
    SVG.appendChild(sv("text", { class: "grp", x: pad, y }, T("map_grp_shared")));
    y += 8;
    const shared = b.memories.filter((m) => !m.local && !m.alias_of)
      .sort((a, c) => (a.kind === "sram" ? 0 : 1) - (c.kind === "sram" ? 0 : 1));
    const perRow = 4, mw = Math.floor((960 - 2 * pad - gap * (perRow - 1)) / perRow);
    shared.forEach((m, i) => {
      const x = pad + (i % perRow) * (mw + gap), yy = y + Math.floor(i / perRow) * 52;
      node(SVG, "mem:" + m.name, "mem", x, yy, mw, 44, m.name + " (" + m.kind.toUpperCase() + ")", fmtB(m.size),
        () => select("mem", m.name), false);
      maxY = yy + 44;
    });
    SVG.setAttribute("viewBox", `0 0 960 ${maxY + 14}`);
  }
  function renderMap() {
    if (!S.board) return;
    const sc = S.status.cores || {}, scc = S.status.cores_code || {};
    for (const [id, n] of Object.entries(mapNodes)) {
      const [kind, key] = id.split(":");
      let pct = null, text = n.base;
      if (kind === "core") {
        const c = S.sample && S.sample.cores[key];
        if (n.disabled) text = (scc[key] ? TC(scc[key], {}, sc[key] || T("not_run")) : (sc[key] || T("not_run"))) + " — " + n.base;
        else if (c && S.status.state === "running" && (S.status.images || {})[key] && !(S.booted && S.booted[key]) && S.tBase != null && S.sample.t_virtual_s - S.tBase < 5) { pct = 0; text = T("booting"); }
        else if (c) { pct = c.load_pct; text = TF("map_load", c.load_pct.toFixed(1), c.mips.toFixed(0)); }
      } else if (kind === "mem") {
        pct = memPct(key);
        if (pct != null) text = `${pct.toFixed(1)} % de ${fmtB(S.sample.memory[key].size)}`;
      }
      n.label.textContent = text;
      n.fill.setAttribute("width", pct == null ? 0 : Math.max(0, Math.min(100, pct)) / 100 * n.w);
      n.g.setAttribute("class", "node" + (n.disabled ? " disabled" : "") + (pct == null ? "" : " lvl-" + lvl(pct)) +
        (S.sel === id ? " sel" : ""));
    }
  }
  function select(kind, key) {
    S.sel = kind + ":" + key;
    renderMap(); renderDetail();
  }
  function renderDetail() {
    const d = $("detail"); clear(d);
    d.appendChild(el("h2", {}, T("d_detail")));
    if (!S.sel) { d.appendChild(el("p", { class: "muted" }, T("d_click"))); return; }
    const [kind, key] = S.sel.split(":");
    const rows = [];
    let goto = null;
    if (kind === "core" || kind === "npu") {
      const c = S.board.cores.find((x) => x.id === key);
      rows.push([kind === "npu" ? "NPU" : T("d_core"), kind === "npu" ? c.npu : c.id], [T("d_type"), c.type],
        [T("d_freq"), c.freq_hz / 1e6 + " MHz"], ["FPU", c.fpu || "—"], ["MVE", c.mve ? T("yes") : T("no")],
        [T("d_exec"), c.executable ? T("yes") : T("d_noexec")]);
      if (c.npu) rows.push([T("d_npu"), c.npu]);
      const s = S.sample && S.sample.cores[key];
      if (s) rows.push([T("d_load"), s.load_pct.toFixed(1) + " % (CPI = 1)"], ["MIPS", s.mips.toFixed(1)], ["WFI", s.wfi_pct.toFixed(1) + " %"]);
      const img = (S.status.images || {})[key];
      if (img) rows.push([T("d_image"), img]);
      const slot = S.board.atoc_slots.filter((a) => a.core === key);
      slot.forEach((a) => rows.push([T("d_slot") + " " + a.kind, `${a.name} @ ${hex(a.base)} (${fmtB(a.size)})`]));
      if (c.executable && kind === "core") goto = key;
    } else {
      const m = S.board.memories.find((x) => x.name === key);
      rows.push([T("d_region"), m.name], [T("d_type"), m.kind], ["Base", hex(m.base)], [T("d_end"), hex(m.end)], [T("d_size"), fmtB(m.size) + " (" + m.size + " o)"],
        [T("d_visible"), m.visible_to.join(", ")], [T("d_local"), m.local ? T("d_local_yes") : T("no")]);
      if (m.alias_of) rows.push([T("d_alias"), m.alias_of]);
      const s = S.sample && S.sample.memory[key];
      if (s) rows.push([T("d_static"), fmtB(s.static_bytes)], ["Watermark", fmtB(s.watermark_bytes)]);
    }
    const dl = el("dl");
    rows.forEach(([k, v]) => { dl.appendChild(el("dt", {}, k)); dl.appendChild(el("dd", {}, String(v))); });
    d.appendChild(dl);
    if (goto) {
      const b = el("button", { type: "button" }, T("d_opencore"));
      b.style.marginTop = "10px";
      b.addEventListener("click", () => { S.core = goto; showView("cores"); });
      d.appendChild(b);
    }
  }

  // ---------- cœurs ----------
  function execCores() { return S.board ? S.board.cores.filter((c) => c.executable) : []; }
  function renderCoresView() {
    if (!S.board) return;
    const cores = execCores();
    if (!S.core || !cores.some((c) => c.id === S.core)) S.core = cores.length ? cores[0].id : null;
    const tabs = $("core-tabs"); clear(tabs);
    cores.forEach((c) => {
      const b = el("button", { type: "button", role: "tab", "aria-selected": String(c.id === S.core) }, c.id);
      b.addEventListener("click", () => { S.core = c.id; destroyCharts(); renderCoresView(); });
      tabs.appendChild(b);
    });
    renderUart();
    ensureCharts();
    updateCharts();
    loadProfile();
    stopProfile();
    S.profTimer = setInterval(loadProfile, 5000);
  }
  function stopProfile() { if (S.profTimer) { clearInterval(S.profTimer); S.profTimer = null; } }
  function destroyCharts() { for (const k of Object.keys(S.charts)) { S.charts[k].destroy(); delete S.charts[k]; } }
  function ensureCharts() {
    if (S.charts.load || !S.core) return;
    const mk = (host, label, color, max) => {
      const box = $(host);
      clear(box);
      const w = Math.max(280, box.clientWidth || 400);
      const grid = { stroke: cssVar("--grid"), width: 1 }, axis = cssVar("--muted");
      return new uPlot({
        width: w, height: 190,
        scales: { x: { time: false, range: (u, mn, mx) => [Math.max(0, mx - WINDOW_S), Math.max(WINDOW_S, mx)] },
                  y: { range: max ? [0, max] : (u, mn, mx) => [0, Math.max(1, mx * 1.15)] } },
        axes: [{ stroke: axis, grid, ticks: grid, label: "temps virtuel (s)" }, { stroke: axis, grid, ticks: grid }],
        series: [{}, { label, stroke: color, width: 2, fill: color + "22" }],
        legend: { show: true },
      }, [[], []], box);
    };
    S.charts.load = mk("chart-load", "charge %", cssVar("--s1"), 100);
    S.charts.mips = mk("chart-mips", "MIPS", cssVar("--s2"), null);
  }
  function updateCharts() {
    if (!S.core || !S.charts.load) return;
    const h = S.hist[S.core] || { t: [], load: [], mips: [] };
    S.charts.load.setData([h.t, h.load]);
    S.charts.mips.setData([h.t, h.mips]);
  }
  window.addEventListener("resize", () => {
    if (S.view !== "cores") return;
    for (const [k, c] of Object.entries(S.charts)) {
      const box = $(k === "load" ? "chart-load" : "chart-mips");
      c.setSize({ width: Math.max(280, box.clientWidth), height: 190 });
    }
  });

  function renderUart() {
    const pre = $("uart"); if (!pre || !S.core) return;
    const stick = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 20;
    clear(pre);
    const lines = S.uart[S.core] || [];
    if (!lines.length) pre.textContent = T("no_uart");
    lines.forEach((l) => {
      const t = el("span", { class: "t" }, "[" + Number(l.t).toFixed(3) + "] ");
      pre.appendChild(t); pre.appendChild(document.createTextNode(l.text + "\n"));
    });
    if (stick) pre.scrollTop = pre.scrollHeight;
  }
  async function loadProfile() {
    const core = S.core; if (!core) return;
    const tb = $("prof-table").tBodies[0];
    try {
      const p = await api("/api/profile/" + encodeURIComponent(core));
      if (core !== S.core) return;
      $("prof-fake").hidden = !p.fake;
      $("prof-note").textContent = p.message ? TC(p.code, p.params, p.message) : (p.approximation || "");
      clear(tb);
      (p.functions || []).forEach((f) => {
        const tr = el("tr");
        tr.appendChild(el("td", {}, f.name));
        tr.appendChild(el("td", { class: "num" }, f.pct.toFixed(1)));
        const td = el("td"); const bar = el("span", { class: "bar" }); const b = el("b");
        b.style.width = Math.min(100, f.pct) + "%"; bar.appendChild(b); td.appendChild(bar); tr.appendChild(td);
        tb.appendChild(tr);
      });
    } catch (e) { clear(tb); $("prof-note").textContent = T("prof_na") + " : " + e.message; }
  }

  // ---------- mémoire ----------
  function renderMemory() {
    const list = $("mem-list");
    if (!S.board) return;
    if (!S.sample) { list.textContent = T("wait_sample"); return; }
    clear(list);
    S.board.memories.filter((m) => !m.alias_of).forEach((m) => {
      const s = S.sample.memory[m.name]; if (!s) return;
      const size = s.size || m.size;
      const stPct = 100 * s.static_bytes / size;
      const wmPct = s.watermark_bytes != null ? 100 * s.watermark_bytes / size : null;
      const top = Math.max(stPct, wmPct || 0);
      const row = el("div", { class: "mem " + (top >= THRESH_HOT ? "hot" : top >= 70 ? "warn" : "") });
      const nm = el("div", { class: "nm" }, m.name);
      nm.appendChild(el("small", {}, `${m.kind}${m.local ? " · locale " + m.visible_to[0] : ""} · ${hex(m.base)}`));
      const track = el("div", { class: "track", role: "img",
        "aria-label": `${m.name} : statique ${stPct.toFixed(1)} %` + (wmPct != null ? `, watermark ${wmPct.toFixed(1)} %` : "") });
      const wm = el("div", { class: "wm" }); wm.style.width = Math.min(100, wmPct || 0) + "%";
      const st = el("div", { class: "st" }); st.style.width = Math.min(100, stPct) + "%";
      track.appendChild(wm); track.appendChild(st);
      const txt = el("div", {}, `statique ${fmtB(s.static_bytes)} (${stPct.toFixed(1)} %)` +
        (wmPct != null ? ` · watermark ${fmtB(s.watermark_bytes)} (${wmPct.toFixed(1)} %)` : " · watermark n/d") + ` / ${fmtB(size)} `);
      if (top >= THRESH_HOT) txt.appendChild(el("span", { class: "alert" }, "⚠ > 85 %"));
      row.appendChild(nm); row.appendChild(track); row.appendChild(txt);
      list.appendChild(row);
    });
  }

  // ---------- timeline ----------
  const KIND_LABEL = { mhu: "MHU", fault: "Fault", get unmapped() { return T("kind_unmapped"); } };
  document.querySelectorAll(".filters input").forEach((i) => i.addEventListener("change", renderTimeline));
  function renderTimeline() {
    const on = new Set([...document.querySelectorAll(".filters input:checked")].map((i) => i.dataset.kind));
    const tb = $("tl-table").tBodies[0]; clear(tb);
    const evs = S.events.filter((e) => on.has(e.kind)).slice(0, 200);
    $("tl-empty").hidden = evs.length > 0;
    evs.forEach((e) => {
      const tr = el("tr");
      tr.appendChild(el("td", { class: "num" }, Number(e.t).toFixed(4)));
      tr.appendChild(el("td", { class: "kind-" + e.kind }, KIND_LABEL[e.kind] || e.kind));
      tr.appendChild(el("td", {}, e.core || ""));
      tr.appendChild(el("td", {}, evText(e)));
      tb.appendChild(tr);
    });
  }

  // ---------- compatibilité ----------
  const badge = (v, cls = "") => el("span", { class: `badge v-${v} ${cls}` }, v);
  function renderReport(r, out) {
    const head = el("p");
    head.appendChild(document.createTextNode(`${r.image} · ${r.core} · ${T("ver_verdict")} `));
    head.appendChild(badge(r.verdict, "big"));
    out.appendChild(head);
    const t = el("table", { class: "tbl" });
    const hd = el("thead"); const hr = el("tr");
    [T("ver_rule"), T("ver_v"), T("ver_measured"), T("ver_limit"), T("ver_expl")].forEach((h) => hr.appendChild(el("th", {}, h)));
    hd.appendChild(hr); t.appendChild(hd);
    const tb = el("tbody");
    r.rules.forEach((x) => {
      const tr = el("tr");
      tr.appendChild(el("td", {}, TC(x.code, x.params, x.title || x.id)));
      const td = el("td"); td.appendChild(badge(x.verdict)); tr.appendChild(td);
      tr.appendChild(el("td", {}, x.measured == null ? "—" : (x.measured_texts && x.measured_texts[LANG]) || String(x.measured)));
      tr.appendChild(el("td", {}, x.limit == null ? "—" : (x.limit_texts && x.limit_texts[LANG]) || String(x.limit)));
      tr.appendChild(el("td", {}, (x.detail_texts && x.detail_texts[LANG]) || (x.detail_code ? TC(x.detail_code, x.detail_params, x.message) : x.message)));
      tb.appendChild(tr);
    });
    t.appendChild(tb); out.appendChild(t);
    out.appendChild(el("h2", {}, T("ver_regions")));
    const list = el("div", { class: "memlist" });
    Object.entries(r.regions_usage || {}).forEach(([name, u]) => {
      const pct = u.pct != null ? u.pct : 100 * u.used_bytes / u.size_bytes;
      const row = el("div", { class: "mem " + (pct > 100 ? "hot" : pct > 85 ? "hot" : pct >= 70 ? "warn" : "") });
      row.appendChild(el("div", { class: "nm" }, name));
      const track = el("div", { class: "track", role: "img", "aria-label": `${name} : ${pct.toFixed(1)} %` });
      const st = el("div", { class: "st" }); st.style.width = Math.min(100, pct) + "%"; track.appendChild(st);
      row.appendChild(track);
      row.appendChild(el("div", {}, `${fmtB(u.used_bytes)} / ${fmtB(u.size_bytes)} (${pct.toFixed(1)} %)` +
        (u.reserved_bytes ? " · " + TF("npu_reserved", fmtB(u.reserved_bytes)) : "")));
      list.appendChild(row);
    });
    out.appendChild(list);
  }

  // ---------- exemples / import / vérification ----------
  const plain = (t) => String(t || "").replace(/\*\*(.+?)\*\*/g, "$1").replace(/`([^`]+)`/g, "$1").replace(/^#+\s*/gm, "").replace(/\[([^\]]+)\]\([^)]*\)/g, "$1");
  const coreLabel = (c) => c.replace("m55_", "M55-").toUpperCase();
  let EXAMPLES = null;
  async function loadExamples() {
    $("ex-msg").textContent = EXAMPLES ? "" : T("ex_loading");
    try { EXAMPLES = await api("/api/examples"); $("ex-msg").textContent = ""; }
    catch (e) { $("ex-msg").textContent = T("err_http") + " : " + e.message; return; }
    renderExamples();
  }
  function actionButtons(box, elfs, name) {      // elfs : {core: chemin}
    const b1 = el("button", { type: "button" }, T("ex_verify")), b2 = el("button", { type: "button", class: "primary" }, T("ex_simulate"));
    b1.addEventListener("click", () => verifyElfs(elfs));
    b2.addEventListener("click", () => simulateElfs(elfs, name));
    box.appendChild(b1); box.appendChild(b2);
  }
  const EXSTATE = {};   // name -> {msg, log, open} : échec de compilation conservé au changement de langue
  function exStatusEl(name, es) {
    const p = el("p", { class: "ex-status", role: "status" }, es.msg);
    if (es.log) {
      const d = el("details", {}); d.open = !!es.open; d.addEventListener("toggle", () => { es.open = d.open; });
      d.appendChild(el("summary", {}, T("ex_log"))); d.appendChild(el("pre", {}, es.log)); p.appendChild(d);
    }
    return p;
  }
  function renderExamples() {
    const list = $("ex-list"); clear(list);
    if (!EXAMPLES) return;
    if (!EXAMPLES.length) { list.appendChild(el("p", { class: "muted" }, T("ex_none"))); return; }
    EXAMPLES.forEach((x) => {
      const card = el("div", { class: "card ex" });
      const es = EXSTATE[x.name];
      card.appendChild(el("h3", {}, x.name));
      card.appendChild(el("span", { class: "badge " + (x.built ? "v-PASS" : "v-SKIP") }, x.built ? T("ex_built") : T("ex_notbuilt")));
      card.appendChild(el("p", {}, plain(x.desc_code ? TC(x.desc_code, {}, x.description) : x.description)));
      card.appendChild(el("p", { class: "muted" }, T("ex_cores") + " : " + (x.cores || []).map(coreLabel).join(", ")));
      const row = el("div", { class: "inline" });
      actionButtons(row, x.elfs || {});
      row.querySelectorAll("button").forEach((b) => { b.disabled = !x.built; });
      if (!x.built) {
        const bb = el("button", { type: "button" }, T("ex_build"));
        bb.addEventListener("click", () => buildExample(x.name, card));
        row.appendChild(bb);
      }
      card.appendChild(row);
      if (es && !x.built) card.appendChild(exStatusEl(x.name, es));
      list.appendChild(card);
    });
    const missing = EXAMPLES.filter((x) => !x.built);
    if (missing.length) {
      const all = el("button", { type: "button", class: "primary", id: "ex-build-all" }, TF("ex_build_all", missing.length));
      all.addEventListener("click", () => buildMissing(all));
      list.insertBefore(all, list.firstChild);
    }
  }

  // Compile un exemple ; renvoie {ok, error?}. Met à jour EXAMPLES et la carte si card est fourni.
  async function buildExample(name, card, quiet) {
    const row = card && card.querySelector(".inline");
    const btn = row && row.lastChild;
    const old = card && card.querySelector(".ex-status"); if (old) old.remove();
    const status = el("p", { class: "muted ex-status", role: "status" }, T("ex_building"));
    if (card) { card.appendChild(status); if (btn) btn.disabled = true; }
    try {
      const r = await api("/api/examples/" + encodeURIComponent(name) + "/build", { method: "POST" });
      if (r.example) { const i = EXAMPLES.findIndex((e) => e.name === name); if (i >= 0) EXAMPLES[i] = r.example; }
      if (!r.ok) throw Object.assign(new Error(T("ex_build_fail")), { log: r.log_tail });
      delete EXSTATE[name];
      if (!quiet) renderExamples();
      return { ok: true };
    } catch (e) {
      const es = EXSTATE[name] = { msg: TF("ex_build_err", e.message), log: e.log, open: false };
      if (card) { status.remove(); card.appendChild(exStatusEl(name, es)); }
      if (btn) btn.disabled = false;
      return { ok: false, error: e.message };
    }
  }
  async function buildMissing(btn) {
    btn.disabled = true;
    const todo = EXAMPLES.filter((x) => !x.built).map((x) => x.name);
    const failed = [];
    for (let i = 0; i < todo.length; i++) {
      btn.textContent = TF("ex_progress", i + 1, todo.length, todo[i]);
      const r = await buildExample(todo[i], null, true);
      if (!r.ok) failed.push(todo[i] + " (" + r.error + ")");
    }
    renderExamples();
    if (failed.length) $("ex-msg").textContent = TF("ex_build_err", failed.join(", "));
  }

  async function verifyElfs(elfs) {
    showTab("verify");
    const out = $("ver-report"), msg = $("ver-msg"); clear(out); S.lastReport = null;
    for (const [core, path] of Object.entries(elfs)) {
      msg.textContent = TF("ver_running", path.split(/[\\/]/).pop());
      try {
        const r = await api("/api/check/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ elf: path, core }) });
        S.lastReport = r; msg.textContent = ""; renderVerify(r);
      } catch (e) { msg.textContent = T("err_http") + " : " + e.message; return; }
    }
  }
  function renderVerify(r) {
    const wrap = el("div"); renderReport(r, wrap);
    if (r.report_url) {
      const p = el("p"); p.appendChild(el("a", { href: r.report_url, target: "_blank", rel: "noopener" }, T("ver_report")));
      wrap.insertBefore(p, wrap.children[1] || null);
    }
    $("ver-report").appendChild(wrap);
  }

  // options avancées de /api/sim/load : les cinq champs sont toujours envoyés (contrat : champ présent = remplace)
  let CAMERA = null;
  const OPTVAL = { uart: "", stub: "" };   // valeurs exactes du préréglage (ex. stub_fn "a,b")
  const progName = (path) => String(path).split(/[\\/]/).pop().replace(/\.(elf|axf)$/i, "").replace(/_(hp|he)$/, "");
  function simLoadBody(core, path) {
    return {
      core, path,
      se_mock: $("adv-se").checked,
      uart_tx_bypass: $("adv-uart-tx").checked ? (OPTVAL.uart || "uart_send") : "",
      stub_fn: $("adv-stub").checked ? (OPTVAL.stub || "white_balance") : "",
      console_uart: $("adv-console").value.trim(),
      camera_image: $("cam-select").value || "",
    };
  }
  function currentOpts() {
    return { se_mock: $("adv-se").checked, uart_tx_bypass: $("adv-uart-tx").checked ? (OPTVAL.uart || "uart_send") : "", stub_fn: $("adv-stub").checked ? (OPTVAL.stub || "white_balance") : "",
      console_uart: $("adv-console").value.trim(), camera_image: $("cam-select").value || "" };
  }
  // optsDirty : une option a été modifiée à la main depuis le dernier lancement ; elle est alors
  // enregistrée (PUT) sous le programme réellement lancé (jamais sous le précédent).
  let optsDirty = false;
  const simoptsUrl = (prog) => "/api/programs/" + encodeURIComponent(prog) + "/simopts";
  async function saveOpts(prog) {
    if (!prog) return;
    try { await api(simoptsUrl(prog), { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(currentOpts()) }); }
    catch (_) { /* ELF hors build/uploads (404) : options non mémorisées */ }
  }
  async function applyOpts(o) {
    OPTVAL.uart = typeof o.uart_tx_bypass === "string" ? o.uart_tx_bypass : ""; OPTVAL.stub = Array.isArray(o.stub_fn) ? o.stub_fn.join(",") : (typeof o.stub_fn === "string" ? o.stub_fn : "");
    $("adv-se").checked = !!o.se_mock; $("adv-uart-tx").checked = !!o.uart_tx_bypass; $("adv-stub").checked = !!o.stub_fn;
    $("adv-console").value = o.console_uart || "";
    await refreshCams(o.camera_image || "");
    if (o.se_mock || o.uart_tx_bypass || o.stub_fn || o.console_uart || o.camera_image) $("sim-adv").open = true;
  }
  const presetUrl = (prog) => "/api/programs/" + encodeURIComponent(prog) + "/preset";
  // options à appliquer : d'abord celles de l'utilisateur, puis le préréglage (projet / auto) ; null si le programme est inconnu (404)
  async function fetchOpts(prog) {
    let o; try { o = await api(simoptsUrl(prog)); } catch (_) { return null; }
    if (o && Object.keys(o).length) return { o, origin: "user" };
    try { const p = await api(presetUrl(prog)); if (p && p.source && p.options) return { o: p.options, origin: p.source, core: p.core }; } catch (_) { /* pas de préréglage */ }
    return { o: null, origin: "none" };
  }
  function setOrigin(origin) {
    S.optsOrigin = origin;
    const b = $("opts-origin"); b.textContent = T("orig_" + (origin === "project" || origin === "auto" || origin === "user" || origin === "manual" ? origin : "none"));
  }
  async function refreshLinked(prog) {
    S.simLinked = false;
    try { const l = await api("/api/programs"); S.simLinked = (l || []).some((x) => x.name === prog && x.origin === "linked"); } catch (_) { /* ignoré */ }
    $("opts-save-proj").hidden = !S.simLinked;
  }
  async function restoreOpts(prog, core) {
    S.simProg = prog; S.simCore = core || S.simCore;
    await refreshLinked(prog);
    if (optsDirty) { await saveOpts(prog); optsDirty = false; setOrigin("manual"); return; }   // choix manuel : on garde les cases
    const r = await fetchOpts(prog); if (!r) { setOrigin("none"); return; }   // 404 : on garde les cases affichées
    if (r.o) { await applyOpts(r.o); setOrigin(r.origin); return; }
    await saveOpts(prog); setOrigin("none");
  }
  $("opts-save-proj").addEventListener("click", async () => {
    const msg = $("opts-save-msg"); if (!S.simProg || !confirm(T("opts_save_confirm"))) return;
    try {
      await api(simoptsUrl(S.simProg), { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(currentOpts()) });
      const r = await api(presetUrl(S.simProg) + "/save", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ core: S.simCore || (execCores()[0] || {}).id }) });
      msg.textContent = TF("opts_saved", r.path || "e7twin.json");
    } catch (e) { msg.textContent = e.status === 409 ? T("opts_save_409") : e.message; }
  });
  async function refreshCams(selected) {
    const sel = $("cam-select"), keep = selected === undefined ? sel.value : selected;
    let list = [];
    try { const r = await api("/api/camera"); if (Array.isArray(r)) list = r; } catch (_) { /* serveur pas à jour : reste à (aucune) */ }
    clear(sel); sel.appendChild(el("option", { value: "" }, T("cam_none")));
    list.forEach((c) => sel.appendChild(el("option", { value: c.name }, `${c.name} (${c.width}×${c.height})`)));
    sel.value = list.some((c) => c.name === keep) ? keep : "";
  }
  ["adv-se", "adv-uart-tx", "adv-stub", "adv-console", "cam-select"].forEach((id) => $(id).addEventListener("change", () => { optsDirty = true; setOrigin("manual"); }));
  $("cam-file").addEventListener("change", async () => {
    const f = $("cam-file").files[0], info = $("cam-info"); if (!f) return;
    try {
      let r;
      if (/\.npy$/i.test(f.name)) r = await api("/api/camera?name=" + encodeURIComponent(f.name), { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: f });
      else {                                   // image : décodée ici, recadrée au carré, 560x560 RGB
        let bmp; try { bmp = await createImageBitmap(f); } catch (_) { throw new Error(T("cam_img_err")); }
        const rgb = squareRgb(bmp, bmp.width, bmp.height); if (bmp.close) bmp.close();
        const nm = f.name.replace(/\.[^.]+$/, "").replace(/[^A-Za-z0-9_-]/g, "_") || "image";
        try { r = await api("/api/camera/image?name=" + encodeURIComponent(nm) + "&w=" + LIVE.size + "&h=" + LIVE.size, { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: rgb }); }
        catch (e2) { throw new Error(e2.status === 422 ? T("cam_img_422") : e2.message); }
      }
      info.textContent = TF("cam_ok", r.name, r.width, r.height);
      await refreshCams(r.name); optsDirty = true;
    } catch (e) { info.textContent = T("cam_err") + " : " + e.message; }
  });
  refreshCams("");
  // ---------- caméra en direct (écran / webcam du PC) -> POST /api/camera/live ----------
  const LIVE = { stream: null, timer: null, busy: false, sent: 0, size: 560, canvas: document.createElement("canvas"), msg: null };
  const LIVE_KEY = "e7twin-live";
  function liveMsg(key, ...a) { LIVE.msg = key ? [key, a] : null; $("live-msg").textContent = key ? TF(key, ...a) : ""; }
  function liveCount() { $("live-count").textContent = TF("live_sent", LIVE.sent); }
  function liveSaveCfg() { try { localStorage.setItem(LIVE_KEY, JSON.stringify({ src: $("live-src").value, fps: $("live-fps").value })); } catch (_) { /* ignoré */ } }
  function liveUi() {
    const live = $("live-src").value !== "npy", on = !!LIVE.stream;
    $("live-ctl").hidden = !live; $("live-video").hidden = !on;
    $("live-start").disabled = on; $("live-stop").disabled = !on;
    $("live-src").disabled = on; $("cam-file").disabled = $("cam-select").disabled = live && on;
  }
  function liveStop(key) {
    clearTimeout(LIVE.timer); LIVE.timer = null;
    if (LIVE.stream) LIVE.stream.getTracks().forEach((t) => { t.onended = null; t.stop(); });
    LIVE.stream = null; $("live-video").srcObject = null; LIVE.busy = false;
    liveMsg(key || null); liveUi();
  }
  async function liveStart() {
    const src = $("live-src").value; if (src === "npy" || LIVE.stream) return;
    liveMsg(null);
    try {
      const md = navigator.mediaDevices;
      LIVE.stream = src === "screen" ? await md.getDisplayMedia({ video: true, audio: false }) : await md.getUserMedia({ video: true, audio: false });
    } catch (e) { LIVE.stream = null; liveMsg("live_denied"); $("live-msg").textContent += " (" + (e && e.name || e) + ")"; liveUi(); return; }
    LIVE.stream.getTracks().forEach((t) => { t.onended = () => liveStop("live_ended"); });
    const v = $("live-video"); v.srcObject = LIVE.stream; try { await v.play(); } catch (_) { /* aperçu seulement */ }
    LIVE.sent = 0; liveCount(); liveUi(); liveTick();
  }
  function liveFrameRgb() { const v = $("live-video"); return squareRgb(v, v.videoWidth, v.videoHeight); }
  function squareRgb(src, vw, vh) {       // recadrage carré centré -> 560x560 -> RGBA vers RGB (vidéo, image décodée)
    const n = LIVE.size;
    if (!vw || !vh) return null;
    const side = Math.min(vw, vh), c = LIVE.canvas; c.width = c.height = n;
    const ctx = c.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(src, (vw - side) / 2, (vh - side) / 2, side, side, 0, 0, n, n);
    const rgba = ctx.getImageData(0, 0, n, n).data, rgb = new Uint8Array(n * n * 3);
    for (let i = 0, j = 0; i < rgba.length; i += 4, j += 3) { rgb[j] = rgba[i]; rgb[j + 1] = rgba[i + 1]; rgb[j + 2] = rgba[i + 2]; }
    return rgb;
  }
  async function liveTick() {
    if (!LIVE.stream) return;
    const period = 1000 / (Number($("live-fps").value) || 5);
    const next = () => { if (LIVE.stream) LIVE.timer = setTimeout(liveTick, period); };
    if (LIVE.busy) { next(); return; }                        // une seule requête en vol : on saute l'image
    if (S.status.state !== "running") { liveMsg("live_wait"); next(); return; }   // pas de simulation : on réessaie plus tard
    const rgb = liveFrameRgb(); if (!rgb) { next(); return; }
    LIVE.busy = true;
    try {
      const r = await fetch("/api/camera/live?w=" + LIVE.size + "&h=" + LIVE.size, { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: rgb });
      if (r.status === 409) liveMsg("live_wait");
      else if (!r.ok) liveMsg("live_err", r.status);
      else { LIVE.sent++; liveCount(); if (LIVE.msg) liveMsg(null); }
    } catch (_) { liveMsg("live_err", T("net")); }
    LIVE.busy = false; next();
  }
  $("live-src").addEventListener("change", () => { liveSaveCfg(); liveMsg(null); liveUi(); });
  $("live-fps").addEventListener("change", liveSaveCfg);
  $("live-start").addEventListener("click", liveStart);
  $("live-stop").addEventListener("click", () => liveStop(null));
  { let c = null; try { c = JSON.parse(localStorage.getItem(LIVE_KEY)); } catch (_) { /* ignoré */ }
    if (c) { if (["npy", "screen", "webcam"].includes(c.src)) $("live-src").value = c.src; if (["1", "2", "5", "10"].includes(String(c.fps))) $("live-fps").value = String(c.fps); }
    liveUi(); }   // jamais de capture automatique : le navigateur exige un clic

  async function simulateElfs(elfs, name) {
    showTab("sim"); showError("");
    await restoreOpts(name || progName(Object.values(elfs)[0] || ""), Object.keys(elfs)[0]); S.booted = {}; S.streak = {}; S.tBase = null;
    try {
      for (const [core, path] of Object.entries(elfs)) {
        $("sim-hint").textContent = TF("sim_loading", path.split(/[\\/]/).pop(), coreLabel(core));
        await api("/api/sim/load", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(simLoadBody(core, path)) });
      }
      await simAction("start"); $("sim-hint").textContent = T("sim_started");
    } catch (e) { $("sim-hint").textContent = ""; showError(T("err_http") + " : " + e.message); }
  }

  // ---------- tests carte / simu ----------
  let TESTS = null;
  const TSTATE = {};       // name -> {result, boardSig, openUart, openBoard} (survit au changement de langue)
  const tstate = (n) => (TSTATE[n] = TSTATE[n] || { result: null, boardSig: "", openUart: false, openBoard: false });
  const normSig = (s) => String(s || "").replace(/\s+/g, "").toLowerCase();
  function copyBtn(getText) {
    const b = el("button", { type: "button" }, T("tst_copy"));
    b.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(getText()); b.textContent = T("tst_copied"); setTimeout(() => { b.textContent = T("tst_copy"); }, 1500); }
      catch (_) { b.textContent = T("err_action"); }
    });
    return b;
  }
  async function loadTests() {
    $("tst-msg").textContent = TESTS ? "" : T("ex_loading");
    try { TESTS = await api("/api/tests"); $("tst-msg").textContent = ""; }
    catch (e) { $("tst-msg").textContent = T("err_http") + " : " + e.message; return; }
    renderTests();
  }
  function renderTests() {
    const list = $("tst-list"); if (!list) return; clear(list);
    if (!TESTS) return;
    if (!TESTS.length) { list.appendChild(el("p", { class: "muted" }, T("tst_none"))); return; }
    TESTS.forEach((x) => {
      const card = el("div", { class: "card ex", "data-test": x.name });
      card.appendChild(el("h3", {}, x.name));
      card.appendChild(el("span", { class: "badge " + (x.built ? "v-PASS" : "v-SKIP") }, x.built ? T("ex_built") : T("ex_notbuilt")));
      card.appendChild(el("p", {}, plain(x.desc_code ? TC(x.desc_code, {}, x.description) : x.description)));
      card.appendChild(el("p", { class: "muted" }, T("ex_cores") + " : " + (x.cores || []).map(coreLabel).join(", ")));
      const row = el("div", { class: "inline" });
      if (!x.built) {
        const bb = el("button", { type: "button" }, T("ex_build"));
        bb.addEventListener("click", () => buildTest(x.name, card, bb));
        row.appendChild(bb);
      } else {
        const run = el("button", { type: "button", class: "primary" }, T("tst_run"));
        run.addEventListener("click", () => runTest(x.name, card, run));
        row.appendChild(run);
      }
      card.appendChild(row);
      const res = el("div", { class: "tst-result" }); card.appendChild(res);
      if (tstate(x.name).result) renderTestResult(res, x.name, tstate(x.name).result);
      list.appendChild(card);
    });
  }
  async function buildTest(name, card, btn) {
    btn.disabled = true;
    const st = el("p", { class: "muted", role: "status" }, T("ex_building"));
    card.querySelector(".tst-result").replaceChildren(st);
    try {
      const r = await api("/api/examples/" + encodeURIComponent(name) + "/build", { method: "POST" });
      if (!r.ok) throw Object.assign(new Error(T("ex_build_fail")), { log: r.log_tail });
      TESTS = await api("/api/tests"); renderTests();
    } catch (e) {
      st.textContent = TF("ex_build_err", e.message); btn.disabled = false;
      if (e.log) { const d = el("details", {}); d.appendChild(el("summary", {}, T("ex_log"))); d.appendChild(el("pre", {}, e.log)); st.appendChild(d); }
    }
  }
  async function runTest(name, card, btn) {
    btn.disabled = true; const old = btn.textContent; btn.textContent = T("tst_running");
    const res = card.querySelector(".tst-result"); clear(res);
    try {
      const r = await api("/api/tests/" + encodeURIComponent(name) + "/run", { method: "POST" });
      const st = tstate(name); st.result = r; st.boardSig = ""; st.openUart = false; st.openBoard = false; renderTestResult(res, name, r);
    } catch (e) { res.appendChild(el("p", { class: "errs" }, TF("ex_build_err", e.message))); }
    btn.disabled = false; btn.textContent = old;
  }
  function renderTestResult(box, name, r) {
    clear(box);
    const head = el("div", { class: "inline" });
    head.appendChild(el("span", { class: "badge verdict " + (r.ok ? "v-PASS" : "v-FAIL") }, r.ok ? T("tst_ok") : T("tst_fail")));
    head.appendChild(el("span", { class: "muted" }, T("tst_score") + " : " + (r.score == null ? "–" : r.score) + " · " + T("tst_duration") + " : " + (r.duration_s == null ? "–" : Number(r.duration_s).toFixed(1) + " s")));
    box.appendChild(head);
    const sigRow = el("div", { class: "inline" });
    sigRow.appendChild(el("code", { class: "sig" }, r.sig || "—"));
    if (r.sig) sigRow.appendChild(copyBtn(() => r.sig));
    box.appendChild(sigRow);
    const st = tstate(name);
    const dU = el("details", {}); dU.open = st.openUart; dU.addEventListener("toggle", () => { st.openUart = dU.open; }); dU.appendChild(el("summary", {}, T("tst_uart"))); dU.appendChild(el("pre", {}, r.uart || "")); box.appendChild(dU);
    const dB = el("details", {}); dB.open = st.openBoard; dB.addEventListener("toggle", () => { st.openBoard = dB.open; }); dB.appendChild(el("summary", {}, T("tst_board")));
    if (r.board_cmd) { dB.appendChild(el("pre", {}, r.board_cmd)); dB.appendChild(copyBtn(() => r.board_cmd)); }
    else dB.appendChild(el("p", { class: "muted" }, T("tst_no_cmd")));
    dB.appendChild(el("p", { class: "muted" }, T("tst_flash_note")));
    box.appendChild(dB);
    const cmp = el("div", { class: "inline" });
    const inp = el("input", { type: "text", class: "tst-board-sig", placeholder: T("tst_board_sig"), "aria-label": T("tst_board_sig") });
    const out = el("strong", { role: "status" }, "");
    const upd = () => {
      if (!inp.value.trim()) { out.textContent = ""; out.className = ""; return; }
      const same = normSig(inp.value) === normSig(r.sig);
      out.textContent = same ? T("tst_same") : T("tst_diff"); out.className = same ? "tst-same" : "tst-diff";
    };
    inp.value = st.boardSig; upd();
    inp.addEventListener("input", () => { st.boardSig = inp.value; upd(); });
    cmp.appendChild(inp); cmp.appendChild(out); box.appendChild(cmp);
  }

  // import ELF
  function importResult(elf, core, boxId) {
    const box = $(boxId || "imp-result"); clear(box); box.hidden = false;
    const norm = String(elf).replace(/\\/g, "/");
    const bi = norm.lastIndexOf("build/");
    const shown = bi >= 0 ? norm.slice(bi) : norm.split("/").pop();
    const p = el("p", { title: elf }, TF("imp_ok", shown) + " — " + T("mine_added"));
    box.appendChild(p);
    const row = el("div", { class: "inline" });
    actionButtons(row, { [core]: elf });
    const v = el("button", { type: "button" }, T("mine_view"));
    v.addEventListener("click", () => showPview("mine"));
    row.appendChild(v); box.appendChild(row);
    MINE = null; loadMine();
  }
  // Mes programmes
  let MINE = null;
  async function loadMine() {
    $("mine-msg").textContent = MINE ? "" : T("mine_loading");
    try { MINE = await api("/api/programs"); $("mine-msg").textContent = ""; }
    catch (e) { $("mine-msg").textContent = T("err_http") + " : " + e.message; return; }
    renderMine();
  }
  function renderMine() {
    const list = $("mine-list"); clear(list);
    renderLinked();
    if (!MINE) return;
    if (!MINE.length) { list.appendChild(el("p", { class: "muted" }, T("mine_none"))); return; }
    MINE.forEach((x) => {
      const card = el("div", { class: "card ex" });
      card.appendChild(el("h3", {}, x.name));
      card.appendChild(el("span", { class: "badge " + (x.origin === "compiled" ? "v-PASS" : "v-SKIP") }, x.origin === "compiled" ? T("mine_compiled") : x.origin === "linked" ? T("mine_linked") : T("mine_imported")));
      card.appendChild(el("p", { class: "muted" }, T("ex_cores") + " : " + (x.core_guess ? coreLabel(x.core_guess) : "?") + " · " + new Date(x.mtime * 1000).toLocaleString(LOCALE[LANG])));
      const core = x.core_guess || (execCores()[0] || {}).id;
      const row = el("div", { class: "inline" });
      actionButtons(row, { [core]: x.elf }, x.name);
      if (x.has_source) {
        const e = el("button", { type: "button" }, T("mine_edit"));
        e.addEventListener("click", () => editProgram(x, core)); row.appendChild(e);
      }
      const d = el("button", { type: "button" }, T("mine_delete"));
      d.addEventListener("click", () => deleteProgram(x)); row.appendChild(d);
      card.appendChild(row); list.appendChild(card);
    });
  }
  async function editProgram(x, core) {
    try {
      const r = await fetch("/api/programs/" + encodeURIComponent(x.name) + "/source");
      if (!r.ok) throw new Error("HTTP " + r.status);
      $("src-text").value = await r.text();
      $("src-name").value = x.name; if (core) $("src-core").value = core;
      showTab("build");
    } catch (e) { $("mine-msg").textContent = T("err_http") + " : " + e.message; }
  }
  async function deleteProgram(x) {
    if (!confirm(TF("mine_confirm", x.name))) return;
    try { await api("/api/programs/" + encodeURIComponent(x.name), { method: "DELETE" }); MINE = null; loadMine(); }
    catch (e) { $("mine-msg").textContent = e.message; }
  }
  // ---------- Importer : parcours en 3 étapes ----------
  const IMP = { name: null, elf: null, core: null };
  const JSONH = { "Content-Type": "application/json" };
  const stemOf = (path) => String(path).split(/[\/]/).pop().replace(/\.[^.]+$/, "");
  async function selectProgram(name, elf, core) {
    IMP.name = name; IMP.elf = elf; IMP.core = core || (execCores()[0] || {}).id;
    await renderStep2();
  }
  async function renderStep2() {
    const pg = $("st2-prog"), pr = $("st2-preset"), go = $("st3-go");
    if (!IMP.name) { pg.textContent = T("st2_nopick"); clear(pr); go.disabled = true; return; }
    let p = null; try { p = await api(presetUrl(IMP.name)); } catch (_) { /* 404 : programme hors build/uploads */ }
    if (p && p.core) IMP.core = p.core;
    pg.textContent = TF("st2_pick", IMP.name, coreLabel(IMP.core || "?"));
    pr.textContent = p && p.source === "project" ? T("preset_project") : p && p.source === "auto" ? T("preset_auto") : T("preset_none");
    go.disabled = false;
    S.simProg = IMP.name; S.simCore = IMP.core; await refreshLinked(IMP.name);   // le bouton « enregistrer dans le projet » dépend du programme choisi
    if (!optsDirty) { const r = await fetchOpts(IMP.name); if (r && r.o) { await applyOpts(r.o); setOrigin(r.origin); } }   // aperçu dans les options avancées
  }
  $("st3-go").addEventListener("click", () => { if (IMP.elf) simulateElfs({ [IMP.core]: IMP.elf }, IMP.name); });
  $("st2-adv").addEventListener("click", (e) => { e.preventDefault(); showTab("sim"); $("sim-adv").open = true; });
  const httpMsg = (e, map) => (map && map[e.status]) || (T("err_http") + " : " + e.message);
  async function uploadElf(file) {
    const msg = $("imp-msg"); $("imp-result").hidden = true;
    if (!file) { msg.textContent = T("imp_need_elf"); return; }
    msg.textContent = TF("imp_uploading", file.name);
    try {
      const r = await api("/api/upload?name=" + encodeURIComponent(file.name), { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file });
      msg.textContent = ""; const core = r.core_guess || (execCores()[0] || {}).id;
      importResult(r.elf, core); await selectProgram(r.name || stemOf(r.elf), r.elf, core);
    } catch (e) { msg.textContent = httpMsg(e, { 422: T("up_422") }); }
  }
  async function handleFile(file) {
    if (!file) return;
    if (/\.c$/i.test(file.name)) {          // main.c : route vers la compilation existante
      $("src-text").value = await file.text();
      const n = file.name.replace(/\.c$/i, "").replace(/[^A-Za-z0-9_]/g, "_"); if (n) $("src-name").value = n;
      showTab("build"); $("btn-compile").click(); return;
    }
    if (/\.(elf|axf|out)$/i.test(file.name)) return uploadElf(file);
    $("imp-msg").textContent = T("imp_bad_ext");
  }
  const drop = $("drop");
  drop.addEventListener("click", () => $("elf-file").click());
  drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("elf-file").click(); } });
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); handleFile(e.dataTransfer.files[0]); });
  $("elf-file").addEventListener("change", (e) => { handleFile(e.target.files[0]); e.target.value = ""; });
  // lier un fichier / dossier du projet de l'ami
  $("link-btn").addEventListener("click", async () => {
    const msg = $("imp-msg"), path = $("link-path").value.trim(), name = $("link-name").value.trim();
    if (!path) { msg.textContent = T("link_need"); return; }
    const body = { path }; if (name) body.name = name;
    try {
      const r = await api("/api/links", { method: "POST", headers: JSONH, body: JSON.stringify(body) });
      msg.textContent = TF("link_ok", r.name || name || path);
      MINE = null; await loadMine();
      const x = (MINE || []).find((m) => m.name === (r.name || name)); if (x) await selectProgram(x.name, x.elf || x.link_path, x.core_guess);
    } catch (e) { msg.textContent = httpMsg(e, { 404: T("link_404"), 422: T("link_422"), 409: T("link_409") }); }
  });
  function renderLinked() {
    const box = $("linked-list"); clear(box);
    const L = (MINE || []).filter((x) => x.origin === "linked");
    if (!L.length) { box.appendChild(el("p", { class: "muted" }, T("linked_none"))); return; }
    L.forEach((x) => {
      const card = el("div", { class: "card ex linked-card" });
      card.appendChild(el("h3", {}, x.name));
      if (x.exists === false) card.appendChild(el("span", { class: "badge missing" }, T("linked_missing")));
      card.appendChild(el("p", { class: "path", title: x.link_path }, x.link_path || ""));
      if (x.mtime && x.exists !== false) card.appendChild(el("p", { class: "muted" }, T("linked_built") + " : " + new Date(x.mtime * 1000).toLocaleString(LOCALE[LANG])));
      const row = el("div", { class: "inline" });
      const c = el("button", { type: "button", class: "primary" }, T("linked_choose")); c.disabled = x.exists === false;
      c.addEventListener("click", () => selectProgram(x.name, x.elf || x.link_path, x.core_guess));
      const d = el("button", { type: "button" }, T("linked_unlink"));
      d.addEventListener("click", async () => {
        try { await api("/api/programs/" + encodeURIComponent(x.name), { method: "DELETE" }); if (IMP.name === x.name) { IMP.name = IMP.elf = null; renderStep2(); } MINE = null; loadMine(); }
        catch (e) { $("imp-msg").textContent = e.message; }
      });
      row.appendChild(c); row.appendChild(d); card.appendChild(row); box.appendChild(card);
    });
  }

  // compilation d'un main.c
  $("src-file").addEventListener("change", async (e) => {
    const f = e.target.files[0]; if (!f) return;
    $("src-text").value = await f.text();
    const n = f.name.replace(/\.c$/i, "").replace(/[^A-Za-z0-9_]/g, "_"); if (n) $("src-name").value = n;
  });
  $("btn-compile").addEventListener("click", async () => {
    const msg = $("bld-msg"), errs = $("bld-errors"), logBox = $("bld-log-box");
    clear(errs); logBox.hidden = true; $("bld-result").hidden = true;
    const text = $("src-text").value;
    if (!text.trim()) { msg.textContent = T("imp_empty_src"); return; }
    msg.textContent = T("imp_compiling"); $("btn-compile").disabled = true;
    const core = $("src-core").value, name = $("src-name").value.trim() || "main";
    try {
      const r = await api("/api/build/source?core=" + encodeURIComponent(core) + "&name=" + encodeURIComponent(name),
        { method: "POST", headers: { "Content-Type": "text/plain; charset=utf-8" }, body: text });
      if (r.log) { $("bld-log").textContent = r.log; logBox.hidden = false; }
      if (r.ok && r.elf) { msg.textContent = ""; importResult(r.elf, r.core_guess || core, "bld-result"); }
      else {
        msg.textContent = T("imp_failed");
        const ul = el("ul", { class: "errs" });
        (r.errors || []).forEach((x) => ul.appendChild(el("li", {}, `${x.file ? String(x.file).split(/[\\/]/).pop() : ""} ${TF("imp_err_line", x.line)}${x.col ? ":" + x.col : ""} — ${TC(x.code, x.params, x.message)}`)));
        errs.appendChild(ul);
      }
    } catch (e) { msg.textContent = T("err_http") + " : " + e.message; }
    finally { $("btn-compile").disabled = false; }
  });

  // ---------- NPU ----------
  async function loadNpuList() {
    const sel = $("npu-select"), out = $("npu-report"), msg = $("npu-msg");
    let list = [];
    try { list = await api("/api/npu"); } catch (e) { msg.textContent = T("fail") + " : " + e.message; return; }
    clear(sel); clear(out);
    if (!list.length) {
      msg.textContent = T("npu_none");
      sel.disabled = true; return;
    }
    msg.textContent = ""; sel.disabled = false;
    list.forEach((r) => sel.appendChild(el("option", { value: r.model }, r.model)));  // déjà trié du plus récent au plus ancien
    loadNpuReport(list[0].model);
  }
  $("npu-select").addEventListener("change", (e) => loadNpuReport(e.target.value));
  async function loadNpuReport(stem) {
    const out = $("npu-report"), msg = $("npu-msg");
    clear(out); msg.textContent = T("loading");
    try { renderNpu(await api("/api/npu/" + encodeURIComponent(stem)), out); msg.textContent = ""; }
    catch (e) { msg.textContent = T("fail") + " : " + e.message; }
  }
  function renderNpu(r, out) {
    out.appendChild(el("p", {}, `${r.model} · ${fmtB(r.model_bytes)} · Vela ${r.vela_version || "?"} · ${T("npu_wreg")} ${r.weights_region}`));
    Object.entries(r.results || {}).forEach(([id, x]) => {
      out.appendChild(el("h2", {}, `${x.accelerator || id} → ${x.core}`));
      if (!x.ok) { out.appendChild(el("p", { class: "muted" }, T("npu_failed") + " : " + (x.error || T("unknown")))); return; }
      const t = el("table", { class: "tbl" });
      const rows = [
        [T("n_lat"), (x.inference_time_s * 1000).toFixed(2) + " ms"],
        [T("n_thr"), x.inferences_per_s.toFixed(1) + " inf/s"],
        [T("n_cyc"), String(x.cycles_total)],
        [T("n_ops"), String(x.npu_operators)],
        [T("n_cpu"), String(x.cpu_operators) +
          (Object.keys(x.cpu_op_types || {}).length ? " (" + Object.entries(x.cpu_op_types).map(([k, n]) => k + " ×" + n).join(", ") + ")" : "")],
        [T("n_w"), fmtB(x.weights_bytes)],
      ];
      const tb = el("tbody");
      rows.forEach(([k, v]) => { const tr = el("tr"); tr.appendChild(el("th", { scope: "row" }, k)); tr.appendChild(el("td", {}, v)); tb.appendChild(tr); });
      t.appendChild(tb); out.appendChild(t);
      const bud = x.sram_budget_bytes, over = x.sram_bytes > bud || !x.fits;
      const pct = bud ? 100 * x.sram_bytes / bud : 100;
      const row = el("div", { class: "mem " + (over ? "hot" : pct >= 70 ? "warn" : "") });
      row.appendChild(el("div", { class: "nm" }, "Arena SRAM"));
      const track = el("div", { class: "track", role: "img", "aria-label": TF("npu_arena_aria", pct.toFixed(1)) });
      const st = el("div", { class: "st" }); st.style.width = Math.min(100, pct) + "%"; track.appendChild(st);
      row.appendChild(track);
      row.appendChild(el("div", {}, `${fmtB(x.sram_bytes)} / ${fmtB(bud)} (${pct.toFixed(1)} %)` + (over ? " · " + T("npu_over") : "")));
      const ml = el("div", { class: "memlist" }); ml.appendChild(row); out.appendChild(ml);
      (x.vela_warnings || []).forEach((w) => out.appendChild(el("p", { class: "muted" }, "⚠ " + w)));
    });
  }

  // ---------- démarrage ----------
  async function init() {
    connect();
    try {
      S.board = await api("/api/board");
      $("board-name").textContent = "— " + (S.board.info.name || "");
      buildMap(); renderMap();
      S.core = execCores().length ? execCores()[0].id : null;
      applyStatus(await api("/api/sim/status"));
    } catch (e) { showError(T("board_err") + " : " + e.message); }
    const v = location.hash.slice(1);   // ex. /#cores ou /#verify : lien direct vers une vue
    await loadCatalog(); applyLang();
    if (document.querySelector(`#nav-sub [data-view="${v}"]`)) showView(v);
    else if (document.querySelector(`#nav-top [data-tab="${v}"]`)) showTab(v);
    else showTab("programs");
  }
  // ---------- récap (relecture hors simulation : aucune route /api/sim n'est appelée) ----------
  const REC = { id: null, data: null, sum: null, meta: null, t: 0, dur: 0, playing: false, raf: 0, last: 0, charts: {}, frames: [], toastTimer: 0 };
  const PALETTE = ["--s1", "--s2", "--ok", "--hot", "--warn", "--accent", "#8e44ad", "#16a085", "#d35400", "#7f8c8d", "#c2185b", "#2e7d32"];
  const palCol = (i) => { const v = PALETTE[i % PALETTE.length]; return v.startsWith("--") ? cssVar(v) : v; };
  function toast(msg, cls, link) {
    const t = $("toast"); clear(t); t.className = "toast" + (cls ? " " + cls : "");
    t.appendChild(el("div", {}, msg.head)); if (msg.path) t.appendChild(el("code", {}, msg.path));
    if (link) { const a = el("a", { href: "#recap", style: "display:block;margin-top:.4rem" }, T("recap_open")); a.addEventListener("click", (e) => { e.preventDefault(); t.hidden = true; link(); }); t.appendChild(a); }
    t.hidden = false; clearTimeout(REC.toastTimer); REC.toastTimer = setTimeout(() => { t.hidden = true; }, 12000);
  }
  $("btn-recap").addEventListener("click", async () => {
    try {
      const r = await api("/api/recap", { method: "POST" });
      toast({ head: T("recap_ok"), path: r.path }, "", () => { showTab("recap"); openRecap(r.id); });
    } catch (e) {
      toast({ head: e.status === 409 ? T("recap_409") : TF("recap_err", e.message) }, "err");
    }
  });
  async function loadRecaps() {
    let list = [];
    try { list = await api("/api/recaps"); } catch (e) { showError(TF("recap_err", e.message)); return; }
    const tb = $("recap-rows"); clear(tb);
    $("recap-empty").hidden = list.length > 0; $("recap-table").hidden = !list.length;
    list.forEach((r) => {
      const tr = el("tr"); tr.appendChild(el("td", {}, r.program));
      tr.appendChild(el("td", {}, r.created ? String(r.created).replace("T", " ").slice(0, 19) : r.id));
      tr.appendChild(el("td", {}, Number(r.duration_virtual_s || 0).toFixed(1) + " s"));
      const td = el("td"); const b = el("button", { type: "button" }, T("recap_open_row")); b.addEventListener("click", () => openRecap(r.id)); td.appendChild(b); tr.appendChild(td);
      tb.appendChild(tr);
    });
  }
  async function openRecap(id) {
    recapStop();
    $("recap-detail").hidden = false; $("recap-title").textContent = T("recap_loading");
    try {
      const [m, d] = await Promise.all([api("/api/recaps/" + encodeURIComponent(id)), api("/api/recaps/" + encodeURIComponent(id) + "/data")]);
      REC.id = id; REC.meta = m.recap || {}; REC.sum = m.summary || {}; REC.data = d;
      d.samples.sort((a, b) => a.t_virtual_s - b.t_virtual_s);
      REC.frames = (d.frames || []).map((f) => parseInt(f, 10)).filter((n) => !isNaN(n)).sort((a, b) => a - b);
      const last = d.samples.length ? d.samples[d.samples.length - 1].t_virtual_s : 0;
      REC.dur = Math.max(Number(REC.meta.duration_virtual_s || 0), last, 0.1); REC.t = 0;
    } catch (e) { $("recap-title").textContent = TF("recap_err", e.message); return; }
    $("recap-title").textContent = (REC.meta.program || id) + " — " + REC.id;
    $("rp-bar").max = String(Math.round(REC.dur * 1000)); $("rp-t").max = String(REC.dur);
    $("rp-dur").textContent = "/ " + REC.dur.toFixed(1) + " s";
    Object.values(REC.charts).forEach((c) => c.destroy()); REC.charts = {};
    recapNpuMarks(); recapCharts(); recapBilan(); recapRender();
  }
  function recapCharts() {
    const smp = REC.data.samples, ts = smp.map((s) => s.t_virtual_s);
    const grid = { stroke: cssVar("--grid"), width: 1 }, axis = cssVar("--muted");
    const mk = (host, keys, get, max) => {
      const box = $(host); clear(box);
      const series = [{}].concat(keys.map((k, i) => ({ label: k, stroke: palCol(i), width: 2 })));
      const data = [ts].concat(keys.map((k) => smp.map((s) => get(s, k))));
      const lg = el("div", { class: "rc-legend" });
      keys.forEach((k, i) => { const it = el("span", { class: "rc-leg" }); const sw = el("i"); sw.style.background = palCol(i); it.appendChild(sw); it.appendChild(document.createTextNode(k)); lg.appendChild(it); });
      const plot = el("div"); box.appendChild(plot); box.appendChild(lg);
      return new uPlot({
        width: Math.max(280, box.clientWidth || 400), height: 180, series,
        scales: { x: { time: false, range: () => [0, REC.dur] }, y: { range: max ? [0, max] : (u, a, b) => [0, Math.max(1, b * 1.15)] } },
        axes: [{ stroke: axis, grid, ticks: grid }, { stroke: axis, grid, ticks: grid }],
        legend: { show: false }, cursor: { drag: { x: false, y: false } },
        hooks: {
          draw: [(u) => { const x = u.valToPos(REC.t, "x", true), c = u.ctx; c.save(); c.strokeStyle = cssVar("--fg"); c.lineWidth = 2; c.beginPath(); c.moveTo(x, u.bbox.top); c.lineTo(x, u.bbox.top + u.bbox.height); c.stroke(); c.restore(); }],
          ready: [(u) => { u.over.addEventListener("click", (e) => { recapSeek(u.posToVal(e.clientX - u.over.getBoundingClientRect().left, "x")); }); }],
        },
      }, data, plot);
    };
    const cores = Object.keys((smp[0] || {}).cores || {}), mems = Object.keys((smp[0] || {}).memory || {}).filter((k) => !((REC.sum.memory || {})[k] || {}).alias_of).filter((k) => smp.some((s) => ((s.memory || {})[k] || {}).watermark_bytes > 0));
    REC.charts.load = mk("rc-load", cores, (s, k) => ((s.cores || {})[k] || {}).load_pct ?? null, 100);
    REC.charts.mem = mk("rc-mem", mems, (s, k) => { const m = (s.memory || {})[k]; return m && m.size ? 100 * (m.watermark_bytes ?? m.static_bytes ?? 0) / m.size : null; }, 100);
  }
  function recapNpuMarks() {      // une graduation par job sur la barre de temps (pas de liste)
    const c = $("rp-npubar"), w = c.width = 1000, h = c.height = 10, g = c.getContext("2d");
    g.clearRect(0, 0, w, h); g.fillStyle = cssVar("--s2");
    REC.data.npu.forEach((j) => { g.globalAlpha = 0.5; g.fillRect(Math.min(w - 1, Math.round(j.t_start / REC.dur * w)), 0, 1, h); });
    g.globalAlpha = 1; c.hidden = !REC.data.npu.length;
  }
  function recapSeek(t) { REC.t = Math.min(REC.dur, Math.max(0, Number(t) || 0)); recapRender(); }
  function recapRender() {
    if (!REC.data) return;
    const t = REC.t, d = REC.data;
    $("rp-bar").value = String(Math.round(t * 1000));
    if (document.activeElement !== $("rp-t")) $("rp-t").value = t.toFixed(2);
    Object.values(REC.charts).forEach((c) => c.redraw(false, false));
    // pile : dernier échantillon <= t
    let cur = null; for (const s of d.samples) { if (s.t_virtual_s <= t) cur = s; else break; }
    const st = $("rp-stack"); clear(st);
    if (cur) { const parts = Object.entries(cur.memory || {}).filter(([, m]) => m.watermark_bytes != null && m.size).map(([k, m]) => k + " " + fmtB(m.watermark_bytes) + "/" + fmtB(m.size)); st.textContent = T("recap_stack") + " : " + parts.join(" · "); }
    // UART jusqu'à t
    const u = d.uart.filter((l) => l.t <= t).slice(-300), pre = $("rp-uart");
    const stick = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 20;
    pre.textContent = u.map((l) => "[" + Number(l.t).toFixed(3) + "] " + (l.core ? l.core + " " : "") + l.text).join("\n");
    if (stick) pre.scrollTop = pre.scrollHeight;
    $("rp-events").textContent = d.events.filter((e) => e.t <= t).slice(-60).map((e) => "[" + Number(e.t).toFixed(3) + "] " + e.kind + " " + (e.core || "") + " " + evText(e)).join("\n");
    // NPU
    const np = $("rp-npu"); clear(np);
    if (!d.npu.length) np.textContent = T("recap_nonpu");
    else {
      const done = d.npu.filter((j) => j.t_end != null && j.t_end <= t).length, run = d.npu.filter((j) => j.t_start <= t && (j.t_end == null || t < j.t_end));
      np.textContent = TF("recap_npu_count", done, d.npu.length) + (run.length ? " · " + TF("recap_npu_run", run.length) : "");
    }
    // image la plus proche
    const img = $("rp-frame"); let best = null, bd = Infinity;
    REC.frames.forEach((f) => { const dd = Math.abs(f - t * 1000); if (dd < bd) { bd = dd; best = f; } });
    img.hidden = best == null; $("rp-noframe").textContent = best == null ? T("recap_noframe") : "";
    if (best != null) { const u2 = "/api/recaps/" + encodeURIComponent(REC.id) + "/frames/" + best + ".png"; if (img.getAttribute("src") !== u2) img.setAttribute("src", u2); img.classList.toggle("rot180", $("display-rot") ? $("display-rot").checked : true); img.alt = best + " ms"; }
  }
  function recapStop() { REC.playing = false; cancelAnimationFrame(REC.raf); const b = $("rp-play"); if (b) b.textContent = "▶"; }
  function recapTick(now) {
    if (!REC.playing) return;
    REC.t += (now - REC.last) / 1000 * Number($("rp-speed").value); REC.last = now;
    if (REC.t >= REC.dur) { REC.t = REC.dur; recapRender(); recapStop(); return; }
    recapRender(); REC.raf = requestAnimationFrame(recapTick);
  }
  $("rp-play").addEventListener("click", () => {
    if (!REC.data) return;
    if (REC.playing) { recapStop(); return; }
    if (REC.t >= REC.dur) REC.t = 0;
    REC.playing = true; $("rp-play").textContent = "⏸"; REC.last = performance.now(); REC.raf = requestAnimationFrame(recapTick);
  });
  $("rp-bar").addEventListener("input", () => recapSeek(Number($("rp-bar").value) / 1000));
  $("rp-t").addEventListener("change", () => recapSeek($("rp-t").value));
  function recapBilan() {
    const box = $("recap-bilan"); clear(box); const s = REC.sum || {};
    box.appendChild(el("h2", {}, T("recap_bilan")));
    const tr = (REC.meta && REC.meta.truncated) || []; if (tr.length) box.appendChild(el("p", { class: "muted" }, TF("recap_trunc", [].concat(tr).join(", "))));
    const cst = s.constats || [];
    if (!cst.length) box.appendChild(el("p", { class: "muted" }, T("recap_noconst")));
    ["bloquant", "ameliorable", "non_utilise"].forEach((k) => {
      const items = cst.filter((c) => c.niveau === k); if (!items.length) return;
      box.appendChild(el("h3", {}, T("recap_k_" + k) + " (" + items.length + ")"));
      items.forEach((c) => { const d = el("div", { class: "cst " + k }); d.appendChild(el("b", {}, c.sujet || "")); d.appendChild(document.createTextNode(TC(c.code, c.params, c.detail || "") + (c.valeur != null && c.valeur !== "" ? " — " + (typeof c.valeur === "number" ? Math.round(c.valeur * 100) / 100 : c.valeur) + (c.unite ? " " + c.unite : "") : ""))); box.appendChild(d); });
    });
    const tbl = (title, head, rows) => { if (!rows.length) return; box.appendChild(el("h3", {}, title)); const t = el("table"); const h = el("tr"); head.forEach((x) => h.appendChild(el("th", {}, x))); t.appendChild(h); rows.forEach((r) => { const q = el("tr"); r.forEach((x) => q.appendChild(el("td", {}, String(x)))); t.appendChild(q); }); box.appendChild(t); };
    const f1 = (v) => v == null ? "—" : Number(v).toFixed(1) + " %";
    tbl(T("recap_cores"), ["", T("recap_load_mean"), T("recap_load_max"), T("recap_load_p95"), T("recap_wfi")], Object.entries(s.cores || {}).map(([k, c]) => [k, f1(c.load_mean_pct), f1(c.load_max_pct), f1(c.load_p95_pct), f1(c.wfi_mean_pct)]));
    tbl(T("recap_memory"), ["", "size", "static", T("recap_peak"), "%"], Object.entries(s.memory || {}).filter(([, m]) => !m.alias_of).map(([k, m]) => [k, fmtB(m.size), fmtB(m.static_bytes), fmtB(m.peak_bytes), f1(m.peak_pct)]));
    tbl(T("recap_stackh"), ["", "watermark", "available", "%"], Object.entries(s.stack || {}).map(([k, m]) => [k, fmtB(m.watermark_bytes), fmtB(m.available_bytes), f1(m.pct)]));
    const n = s.npu;
    if (n) {
      box.appendChild(el("h3", {}, T("recap_npuh")));
      if (n.available === false) box.appendChild(el("p", { class: "muted" }, TF("recap_npu_off", n.raison || n.reason || "—")));
      else {
        const f2 = (v) => v == null ? "—" : Math.round(Number(v) * 100) / 100;
        box.appendChild(el("p", {}, TF("recap_npu_jobs", n.jobs ?? 0) + " — " + f2(n.jobs_per_virtual_s) + " " + T("recap_npu_rate") + " — " + f2(n.ops_mean) + " " + T("recap_npu_ops") + " — " + T("recap_npu_worker") + " " + f2(n.worker_real_ms_mean) + " ms"));
        box.appendChild(el("p", { class: "muted" }, T("recap_npu_nodur")));
        if (n.cores) {
          const act = Object.entries(n.cores).filter(([, c]) => c && c.jobs > 0);
          if (act.length) tbl(T("recap_npuh") + " / " + T("recap_cores"), ["", "jobs", "jobs/s", "ops", "ms PC"], act.map(([k, c]) => [k, c.jobs, f2(c.jobs_per_virtual_s), f2(c.ops_mean), f2(c.worker_real_ms_mean)]));
          else box.appendChild(el("p", { class: "muted" }, T("recap_npu_none")));
        }
      }
    }
    const fid = (REC.meta || {}).fidelite;
    if (fid) {
      const lim = el("div", { class: "limits" }); lim.appendChild(el("h3", {}, T("recap_limits")));
      const fmtV = (v) => {
        if (v === true) return T("recap_on"); if (v === false) return T("recap_off");
        if (v === null || v === undefined || v === "") return "—";
        return String(v);
      };
      const valNode = (v) => {        // chemin : nom du fichier, chemin complet au survol
        const str = fmtV(v);
        if (typeof v === "string" && /^[A-Za-z]:[\\/]|^\//.test(v)) return el("span", { title: v }, v.split(/[\\/]/).filter(Boolean).pop() || v);
        return document.createTextNode(str);
      };
      const listOf = (o) => { const ul = el("ul"); (Array.isArray(o) ? o.map((x) => [null, x]) : Object.entries(o)).forEach(([kk, vv]) => { const li = el("li"); if (kk) li.appendChild(el("b", {}, kk + " : ")); if (vv && typeof vv === "object") li.appendChild(listOf(vv)); else li.appendChild(valNode(vv)); ul.appendChild(li); }); return ul; };
      const add = (k, v) => { if (v && typeof v === "object") lim.appendChild(listOf(v)); else lim.appendChild(el("p", {}, (k ? k + " : " : "") + fmtV(v))); };
      const fc = (REC.meta || {}).fidelite_codes || {};
      const fidT = Object.assign({}, fid); Object.keys(fc).forEach((k) => { if (typeof fid[k] === "string") fidT[k] = TC(fc[k].code, fc[k].params, fid[k]); });
      add("", fidT); box.appendChild(lim);
    }
  }

  // ---------- guide intégré (Markdown servi par /api/guide, rendu minimal sans bibliothèque) ----------
  const GUIDE = { list: null, id: null, cur: null };
  const TABNAMES = { importer: "import", simulation: "sim", "récap": "recap", recap: "recap", "vérification": "verify", verification: "verify", programmes: "programs", tests: "tests", compilation: "build", guide: "guide" };
  const HELP_KW = { import: "importer", sim: "lancer", recap: "récap" };
  const escH = (t) => t.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  const slug = (t) => t.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  const plainMd = (t) => t.replace(/`/g, "").replace(/\*+/g, "").replace(/\[([^\]]*)\]\([^)]*\)/g, "$1");
  function mdInline(t) {
    const codes = [];
    t = t.replace(/`([^`]+)`/g, (_, c) => { codes.push("<code>" + escH(c) + "</code>"); return "\u0000" + (codes.length - 1) + "\u0000"; });
    t = escH(t);
    t = t.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_, a, u) => /^(https?:\/\/|#|\/|[\w./-]+$)/.test(u) ? '<a href="' + u + '"' + (/^https?:/.test(u) ? ' target="_blank" rel="noopener"' : "") + ">" + a + "</a>" : a);
    t = t.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>").replace(/(^|[\s(])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>");
    t = t.replace(/(onglets?\s+(?:<strong>)?)(Importer|Simulation|Récap|Recap|Vérification|Programmes|Tests|Compilation|Guide)(<\/strong>)?/g,
      (m, pre, n, post) => pre + '<a href="#" data-gotab="' + TABNAMES[n.toLowerCase()] + '">' + n + "</a>" + (post || ""));
    return t.replace(/\u0000(\d+)\u0000/g, (_, i) => codes[+i]);
  }
  function mdRender(md) {
    const L = md.replace(/\r/g, "").split("\n"), out = [], toc = []; let i = 0, para = [];
    const flush = () => { if (para.length) { out.push("<p>" + mdInline(para.join(" ")) + "</p>"); para = []; } };
    const cells = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
    while (i < L.length) {
      const ln = L[i]; let m;
      if ((m = /^```\s*(\S*)/.exec(ln))) { flush(); const buf = []; i++; while (i < L.length && !/^```/.test(L[i])) buf.push(L[i++]); i++;
        out.push('<div class="codeblock"><button type="button" class="copy" data-copy>' + escH(T("guide_copy")) + "</button><pre><code>" + escH(buf.join("\n")) + "</code></pre></div>"); continue; }
      if ((m = /^(#{1,6})\s+(.*)$/.exec(ln))) { flush(); const lv = m[1].length, txt = plainMd(m[2]), id = slug(txt);
        if (lv >= 2 && lv <= 3) toc.push({ lv, txt, id });
        out.push("<h" + lv + ' id="g-' + id + '">' + mdInline(m[2]) + "</h" + lv + ">"); i++; continue; }
      if (/^\s*\|.*\|\s*$/.test(ln) && i + 1 < L.length && /^\s*\|?[\s:|-]+\|[\s:|-]*$/.test(L[i + 1])) { flush(); const hd = cells(ln); i += 2; const rows = [];
        while (i < L.length && /^\s*\|.*\|\s*$/.test(L[i])) rows.push(cells(L[i++]));
        out.push("<table><thead><tr>" + hd.map((c) => "<th>" + mdInline(c) + "</th>").join("") + "</tr></thead><tbody>" + rows.map((r) => "<tr>" + r.map((c) => "<td>" + mdInline(c) + "</td>").join("") + "</tr>").join("") + "</tbody></table>"); continue; }
      if (/^\s*([-*]|\d+\.)\s+/.test(ln)) { flush(); const ord = /^\s*\d+\./.test(ln), items = [];
        while (i < L.length && /^\s*([-*]|\d+\.)\s+/.test(L[i])) { let t = L[i++].replace(/^\s*([-*]|\d+\.)\s+/, ""); while (i < L.length && /^\s{2,}\S/.test(L[i]) && !/^\s*([-*]|\d+\.)\s+/.test(L[i])) t += " " + L[i++].trim(); items.push(t); }
        out.push((ord ? "<ol>" : "<ul>") + items.map((t) => "<li>" + mdInline(t) + "</li>").join("") + (ord ? "</ol>" : "</ul>")); continue; }
      if (/^\s*>\s?/.test(ln)) { flush(); const b = []; while (i < L.length && /^\s*>\s?/.test(L[i])) b.push(L[i++].replace(/^\s*>\s?/, "")); out.push("<blockquote>" + mdInline(b.join(" ")) + "</blockquote>"); continue; }
      if (!ln.trim()) { flush(); i++; continue; }
      para.push(ln.trim()); i++;
    }
    flush(); return { html: out.join("\n"), toc };
  }
  function guideScroll(anchor) {
    if (!anchor) return; const t = $("guide-doc").querySelector("#g-" + CSS.escape(anchor)); if (t) t.scrollIntoView({ block: "start" });
  }
  async function openGuide(id, anchor) {
    const msg = $("guide-msg"), doc = $("guide-doc"), toc = $("guide-toc"); clear(doc); clear(toc); msg.hidden = true; $("guide-lang").hidden = true;
    try {
      const g = await api("/api/guide/" + encodeURIComponent(id) + "?lang=" + LANG); GUIDE.id = id;
      $("guide-lang").hidden = !(g.lang && g.lang !== LANG); $("guide-sel").value = id; $("guide-sel").title = g.title_code ? TC(g.title_code, {}, g.title || "") : (g.title || "");
      const r = mdRender(g.markdown || ""); doc.innerHTML = r.html;   // markdown échappé par mdRender
      toc.appendChild(el("strong", {}, T("guide_toc")));
      r.toc.forEach((h) => { const a = el("a", { href: "#g-" + h.id, class: "lv" + h.lv }, h.txt); a.addEventListener("click", (e) => { e.preventDefault(); guideScroll(h.id); }); toc.appendChild(a); });
      guideScroll(anchor);
    } catch (e) { msg.hidden = false; msg.textContent = T("guide_na") + " (" + e.message + ")"; }
  }
  async function loadGuide(id, kw) {
    const sel = $("guide-sel"), msg = $("guide-msg");
    if (!GUIDE.list) {
      try { GUIDE.list = await api("/api/guide"); } catch (e) { GUIDE.list = null; msg.hidden = false; msg.textContent = T("guide_na"); clear($("guide-doc")); clear($("guide-toc")); return; }
      clear(sel); GUIDE.list.forEach((g) => { const o = el("option", { value: g.id }, (g.title_code ? TC(g.title_code, {}, g.title) : g.title) + (g.available ? "" : " — " + T("guide_soon"))); if (!g.available) o.disabled = true; sel.appendChild(o); });
    }
    const first = GUIDE.list.find((g) => g.available); const want = id && GUIDE.list.some((g) => g.id === id && g.available) ? id : (GUIDE.id || (first && first.id));
    if (!want) { msg.hidden = false; msg.textContent = T("guide_soon"); return; }
    await openGuide(want, null);
    if (kw) { const h = [...$("guide-doc").querySelectorAll("h2,h3")].find((x) => slug(x.textContent).includes(slug(kw))); if (h) h.scrollIntoView({ block: "start" }); }
  }
  $("guide-sel").addEventListener("change", () => openGuide($("guide-sel").value));
  $("guide-doc").addEventListener("click", (e) => {
    const g = e.target.closest("[data-gotab]"); if (g) { e.preventDefault(); showTab(g.dataset.gotab); return; }
    const c = e.target.closest("[data-copy]"); if (c) {
      const txt = c.parentElement.querySelector("code").textContent;
      const done = () => { c.textContent = T("guide_copied"); setTimeout(() => { c.textContent = T("guide_copy"); }, 1500); };
      try { navigator.clipboard.writeText(txt).then(done, done); } catch (_) { done(); }
    }
  });
  ["import", "sim", "recap"].forEach((v) => {
    const h = document.querySelector("#view-" + v + " h2"); if (!h) return;
    const b = el("button", { type: "button", class: "help", title: T("guide_help"), "aria-label": T("guide_help") }, "?");
    b.addEventListener("click", () => { showTab("guide"); loadGuide("programme", HELP_KW[v]); });
    h.appendChild(b);
  });
  const WEL_KEY = "e7twin-welcome";
  { let seen = null; try { seen = localStorage.getItem(WEL_KEY); } catch (_) { /* ignoré */ }
    $("welcome").hidden = !!seen;
    $("wel-close").addEventListener("click", () => { $("welcome").hidden = true; try { localStorage.setItem(WEL_KEY, "1"); } catch (_) { /* ignoré */ } });
    $("wel-guide").addEventListener("click", (e) => { e.preventDefault(); showTab("guide"); }); }

  init();
})();
