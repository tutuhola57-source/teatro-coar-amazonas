/**
 * ==============================================================================================
 * SISTEMA AUTÓNOMO "CARPETA ESPEJO" (MIRROR SYNC) • TEATRO COAR AMAZONAS
 * ==============================================================================================
 *
 * REGLA ÚNICA PARA EL ASESOR:
 * "Lo que ves dentro de cada carpeta es exactamente lo que está publicado en la página web."
 *
 * - Para PUBLICAR o ACTUALIZAR: Sube o reemplaza el archivo en su carpeta.
 * - Para ELIMINAR de la web: Simplemente borra el archivo (o subcarpeta) directamente en Drive.
 *   (Si borras algo por error, Google Drive lo conserva 30 días en la Papelera).
 *
 * 4 CARPETAS ESPEJO:
 * 1. 01_Obras_Y_Libretos_PDF      -> PDFs de libretos (public/libretos/)
 * 2. 02_Portadas_Y_Escenas        -> Portadas (<obra>.jpg) y escenas (<obra>_1.jpg)
 * 3. 03_Fotos_Promociones         -> Subcarpetas por elenco (ej. 2026_Elenco_4to/ con N fotos)
 * 4. 04_Banners_Y_Retrato_Asesor  -> banner-principal.* y retrato-asesor.*
 * ==============================================================================================
 */

// CONFIGURACIÓN DE CONEXIÓN
const GITHUB_REPO = "tutuhola57-source/teatro-coar-amazonas";
// Token de acceso para la API de GitHub (en Google Drive ya viene pre-configurado en el archivo local)
const GITHUB_TOKEN = "PEGA_AQUI_TU_GITHUB_PERSONAL_ACCESS_TOKEN";
const GITHUB_BRANCH = "main";
const PARENT_FOLDER_NAME = "Teatro_COAR_Buzon";

const FOLDER_PDFS = "01_Obras_Y_Libretos_PDF";
const FOLDER_PORTADAS = "02_Portadas_Y_Escenas";
const FOLDER_PROMOS = "03_Fotos_Promociones";
const FOLDER_IDENTIDAD = "04_Banners_Y_Retrato_Asesor";

const STATE_PROPERTY_KEY = "MIRROR_STATE_V2";

/**
 * Ejecutar esta función UNA SOLA VEZ al instalar o migrar al modelo Espejo.
 * Configura el disparador de 5 minutos, verifica las 4 carpetas e inicializa el estado sin re-subidas.
 */
function instalarSistemaBuzon() {
  Logger.log("=== INICIANDO INSTALACIÓN ESPEJO • TEATRO COAR AMAZONAS ===");
  const carpetas = obtenerOCrearEstructuraEspejo();
  Logger.log("✔ Estructura de 4 Carpetas Espejo verificada en Google Drive.");

  const triggers = ScriptApp.getProjectTriggers();
  let existeTrigger = false;
  for (let i = 0; i < triggers.length; i++) {
    if (triggers[i].getHandlerFunction() === "sincronizarBuzonTeatro") {
      existeTrigger = true;
      break;
    }
  }
  if (!existeTrigger) {
    ScriptApp.newTrigger("sincronizarBuzonTeatro")
      .timeBased()
      .everyMinutes(5)
      .create();
    Logger.log("✔ Disparador automático de 5 minutos configurado.");
  }

  // Bootstrap inicial contra GitHub para no re-subir archivos ya existentes
  bootstrapEstadoDesdeGitHub(carpetas);
  sincronizarBuzonTeatro();
  Logger.log("=== INSTALACIÓN ESPEJO COMPLETADA CON ÉXITO ===");
}

/**
 * Función principal ejecutada cada 5 minutos por Google Apps Script.
 */
function sincronizarBuzonTeatro() {
  Logger.log("[MIRROR SYNC] Verificando estado en Drive: " + new Date().toLocaleString());
  const carpetas = obtenerOCrearEstructuraEspejo();
  const props = PropertiesService.getScriptProperties();

  let state = {};
  const rawState = props.getProperty(STATE_PROPERTY_KEY);
  if (rawState) {
    try {
      state = JSON.parse(rawState);
    } catch (e) {
      state = {};
    }
  } else {
    state = bootstrapEstadoDesdeGitHub(carpetas);
  }

  // 1. Escanear estado actual de las 4 carpetas en Drive
  const current = {};
  escanearCarpetaPlana(carpetas.pdfs, "libretos", [".pdf"], current);
  escanearCarpetaPlana(carpetas.portadas, "obras", [".jpg", ".jpeg", ".png", ".webp"], current);
  escanearCarpetaPromos(carpetas.promos, current);
  escanearCarpetaPlana(carpetas.identidad, "identidad", [".jpg", ".jpeg", ".png", ".webp"], current);

  let hubChanges = false;
  const newState = {};

  // 2. Detectar archivos NUEVOS o MODIFICADOS -> Subir a GitHub
  const currentKeys = Object.keys(current);
  for (let i = 0; i < currentKeys.length; i++) {
    const key = currentKeys[i];
    const item = current[key];
    const prev = state[key];

    if (!prev || prev.updatedMs !== item.updatedMs || prev.fileId !== item.fileId) {
      Logger.log("[UPSTREAM] Archivo nuevo o actualizado: " + key);
      const ok = subirArchivoAGitHub(item.githubPath, item.file.getBlob(), "feat(mirror): sync " + key + " from Drive");
      if (ok) {
        newState[key] = { fileId: item.fileId, updatedMs: item.updatedMs };
        hubChanges = true;
      } else if (prev) {
        newState[key] = prev;
      }
    } else {
      newState[key] = prev;
    }
  }

  // 3. Detectar archivos o subcarpetas ELIMINADOS de Drive (con Guardia Anti-Wipe)
  const scopes = ["libretos", "obras", "promos", "identidad"];
  const removedTargets = [];

  for (let s = 0; s < scopes.length; s++) {
    const scope = scopes[s];
    const prevInScope = Object.keys(state).filter(function (k) { return k.indexOf(scope + "/") === 0; });
    const currInScope = currentKeys.filter(function (k) { return k.indexOf(scope + "/") === 0; });

    // Guardia Anti-Wipe: si había >=2 elementos y de pronto aparece 0, abortar baja masiva
    if (prevInScope.length >= 2 && currInScope.length === 0) {
      Logger.log("⚠ [ANTI-WIPE] La carpeta '" + scope + "' reportó 0 archivos teniendo " + prevInScope.length + " previos. Baja masiva bloqueada por seguridad.");
      for (let p = 0; p < prevInScope.length; p++) {
        newState[prevInScope[p]] = state[prevInScope[p]];
      }
      continue;
    }

    for (let p = 0; p < prevInScope.length; p++) {
      const k = prevInScope[p];
      if (!current[k]) {
        Logger.log("[BAJA DETECTADA] Eliminado en Drive: " + k);
        removedTargets.push(k);
      }
    }
  }

  if (removedTargets.length > 0) {
    const dispatchOk = enviarDispatchAGitHub("drive_baja", { baja_target: removedTargets.join(",") });
    if (dispatchOk) {
      hubChanges = true;
      Logger.log("✔ Baja atómica enviada a GitHub para " + removedTargets.length + " elemento(s).");
    } else {
      // Conservar claves en state para reintentar si falló la red/token
      for (let r = 0; r < removedTargets.length; r++) {
        const rk = removedTargets[r];
        newState[rk] = state[rk];
      }
    }
  }

  props.setProperty(STATE_PROPERTY_KEY, JSON.stringify(newState));

  if (hubChanges) {
    actualizarResumenDrive(carpetas.root, currentKeys);
  }
}

/**
 * Escanea una carpeta plana (01, 02, 04) deduplicando por slug y conservando el archivo más reciente.
 */
function escanearCarpetaPlana(folder, scope, allowedExts, outMap) {
  const files = folder.getFiles();
  while (files.hasNext()) {
    const file = files.next();
    const name = file.getName();
    const lower = name.toLowerCase();
    if (name.startsWith(".") || name.startsWith("LEEME") || name.startsWith("ESTADO_") || lower.endsWith(".ini")) {
      continue;
    }

    const extMatch = name.match(/(\.[^/.]+)$/);
    const ext = extMatch ? extMatch[1].toLowerCase() : "";
    if (allowedExts.indexOf(ext) === -1) {
      continue;
    }

    const base = name.replace(/\.[^/.]+$/, "");
    const slug = cleanSlug(base);
    const key = scope + "/" + slug + ext;
    const updatedMs = file.getLastUpdated().getTime();

    if (!outMap[key] || updatedMs > outMap[key].updatedMs) {
      const githubPrefix = scope === "libretos" ? "public/libretos/" : "public/img/" + scope + "/";
      outMap[key] = {
        file: file,
        fileId: file.getId(),
        updatedMs: updatedMs,
        githubPath: githubPrefix + slug + ext
      };
    }
  }
}

/**
 * Escanea subcarpetas de 1 nivel dentro de 03_Fotos_Promociones/.
 * Cada subcarpeta es un Elenco/Promoción único con N fotos + info.txt opcional.
 */
function escanearCarpetaPromos(folderPromos, outMap) {
  const subdirs = folderPromos.getFolders();
  while (subdirs.hasNext()) {
    const sub = subdirs.next();
    const promoSlug = cleanSlug(sub.getName());
    const files = sub.getFiles();

    while (files.hasNext()) {
      const file = files.next();
      const name = file.getName();
      const lower = name.toLowerCase();
      if (name.startsWith(".") || lower.endsWith(".ini")) {
        continue;
      }

      const extMatch = name.match(/(\.[^/.]+)$/);
      const ext = extMatch ? extMatch[1].toLowerCase() : "";
      const esImg = [".jpg", ".jpeg", ".png", ".webp"].indexOf(ext) !== -1;
      const esTxt = ext === ".txt";
      if (!esImg && !esTxt) {
        continue;
      }

      const base = name.replace(/\.[^/.]+$/, "");
      const fileSlug = cleanSlug(base);
      const key = "promos/" + promoSlug + "/" + fileSlug + ext;
      const updatedMs = file.getLastUpdated().getTime();

      if (!outMap[key] || updatedMs > outMap[key].updatedMs) {
        outMap[key] = {
          file: file,
          fileId: file.getId(),
          updatedMs: updatedMs,
          githubPath: "public/img/promos/" + promoSlug + "/" + fileSlug + ext
        };
      }
    }
  }
}

/**
 * Inicializa PropertiesService comparando los archivos actuales en Drive contra GitHub
 * para evitar re-subidas redundantes en el primer arranque.
 */
function bootstrapEstadoDesdeGitHub(carpetas) {
  const current = {};
  escanearCarpetaPlana(carpetas.pdfs, "libretos", [".pdf"], current);
  escanearCarpetaPlana(carpetas.portadas, "obras", [".jpg", ".jpeg", ".png", ".webp"], current);
  escanearCarpetaPromos(carpetas.promos, current);
  escanearCarpetaPlana(carpetas.identidad, "identidad", [".jpg", ".jpeg", ".png", ".webp"], current);

  const githubFiles = {};
  listarArchivosGitHub("public/libretos", githubFiles);
  listarArchivosGitHub("public/img/obras", githubFiles);
  listarArchivosGitHub("public/img/promos", githubFiles);
  listarArchivosGitHub("public/img/identidad", githubFiles);

  const seeded = {};
  const keys = Object.keys(current);
  for (let i = 0; i < keys.length; i++) {
    const k = keys[i];
    if (githubFiles[current[k].githubPath]) {
      seeded[k] = { fileId: current[k].fileId, updatedMs: current[k].updatedMs };
    }
  }

  PropertiesService.getScriptProperties().setProperty(STATE_PROPERTY_KEY, JSON.stringify(seeded));
  Logger.log("✔ Bootstrap inicial completado: " + Object.keys(seeded).length + " archivo(s) ya sincronizado(s) en GitHub.");
  return seeded;
}

function listarArchivosGitHub(pathInRepo, outSet) {
  const url = "https://api.github.com/repos/" + GITHUB_REPO + "/contents/" + encodeURI(pathInRepo) + "?ref=" + GITHUB_BRANCH;
  try {
    const resp = UrlFetchApp.fetch(url, {
      method: "get",
      headers: {
        "Authorization": "Bearer " + GITHUB_TOKEN,
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "TeatroCOAR-GoogleAppsScript"
      },
      muteHttpExceptions: true
    });
    if (resp.getResponseCode() !== 200) return;
    const entries = JSON.parse(resp.getContentText());
    if (!Array.isArray(entries)) return;
    for (let i = 0; i < entries.length; i++) {
      if (entries[i].type === "file") {
        outSet[entries[i].path] = true;
      } else if (entries[i].type === "dir") {
        listarArchivosGitHub(entries[i].path, outSet);
      }
    }
  } catch (e) {
    Logger.log("Aviso listarArchivosGitHub (" + pathInRepo + "): " + e.toString());
  }
}

function actualizarResumenDrive(rootFolder, activeKeys) {
  const fechaHora = Utilities.formatDate(new Date(), "America/Lima", "yyyy-MM-dd HH:mm:ss");
  const contenido =
    "======================================================================\n" +
    "ESTADO DE SINCRONIZACIÓN ESPEJO • TEATRO COAR AMAZONAS\n" +
    "======================================================================\n" +
    "Última actualización: " + fechaHora + " (Hora Perú)\n" +
    "Elementos activos sincronizados: " + activeKeys.length + "\n\n" +
    "Portal Web: https://tutuhola57-source.github.io/teatro-coar-amazonas/\n" +
    "======================================================================\n" +
    activeKeys.sort().map(function (k) { return "✔ " + k; }).join("\n") + "\n";

  const existing = rootFolder.getFilesByName("ESTADO_WEB_Y_ENLACES.txt");
  if (existing.hasNext()) {
    existing.next().setContent(contenido);
  } else {
    rootFolder.createFile("ESTADO_WEB_Y_ENLACES.txt", contenido, MimeType.PLAIN_TEXT);
  }
}

function subirArchivoAGitHub(pathInRepo, fileBlob, commitMessage) {
  const url = "https://api.github.com/repos/" + GITHUB_REPO + "/contents/" + encodeURI(pathInRepo);
  let existingSha = null;
  try {
    const getResponse = UrlFetchApp.fetch(url, {
      method: "get",
      headers: {
        "Authorization": "Bearer " + GITHUB_TOKEN,
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "TeatroCOAR-GoogleAppsScript"
      },
      muteHttpExceptions: true
    });
    if (getResponse.getResponseCode() === 200) {
      existingSha = JSON.parse(getResponse.getContentText()).sha;
    }
  } catch (e) {}

  const payload = {
    message: commitMessage,
    content: Utilities.base64Encode(fileBlob.getBytes()),
    branch: GITHUB_BRANCH
  };
  if (existingSha) payload.sha = existingSha;

  try {
    const putResponse = UrlFetchApp.fetch(url, {
      method: "put",
      contentType: "application/json",
      headers: {
        "Authorization": "Bearer " + GITHUB_TOKEN,
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "TeatroCOAR-GoogleAppsScript"
      },
      payload: JSON.stringify(payload),
      muteHttpExceptions: true
    });
    const code = putResponse.getResponseCode();
    return code === 200 || code === 201;
  } catch (err) {
    Logger.log("❌ Excepción subirArchivoAGitHub: " + err.toString());
    return false;
  }
}

function enviarDispatchAGitHub(eventType, clientPayload) {
  const url = "https://api.github.com/repos/" + GITHUB_REPO + "/dispatches";
  try {
    const response = UrlFetchApp.fetch(url, {
      method: "post",
      contentType: "application/json",
      headers: {
        "Authorization": "Bearer " + GITHUB_TOKEN,
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "TeatroCOAR-GoogleAppsScript"
      },
      payload: JSON.stringify({ event_type: eventType, client_payload: clientPayload || {} }),
      muteHttpExceptions: true
    });
    return response.getResponseCode() === 204;
  } catch (err) {
    return false;
  }
}

function obtenerOCrearEstructuraEspejo() {
  let rootFolder = null;
  const roots = DriveApp.getFoldersByName(PARENT_FOLDER_NAME);
  rootFolder = roots.hasNext() ? roots.next() : DriveApp.createFolder(PARENT_FOLDER_NAME);

  return {
    root: rootFolder,
    pdfs: obtenerOCrearSubcarpeta(rootFolder, FOLDER_PDFS),
    portadas: obtenerOCrearSubcarpeta(rootFolder, FOLDER_PORTADAS),
    promos: obtenerOCrearSubcarpeta(rootFolder, FOLDER_PROMOS),
    identidad: obtenerOCrearSubcarpeta(rootFolder, FOLDER_IDENTIDAD)
  };
}

function obtenerOCrearSubcarpeta(parentFolder, subfolderName) {
  const folders = parentFolder.getFoldersByName(subfolderName);
  return folders.hasNext() ? folders.next() : parentFolder.createFolder(subfolderName);
}

function cleanSlug(text) {
  if (!text) return "archivo-" + new Date().getTime();
  let s = text.toLowerCase();
  s = s.replace(/[áàäâ]/g, "a")
       .replace(/[éèëê]/g, "e")
       .replace(/[íìïî]/g, "i")
       .replace(/[óòöô]/g, "o")
       .replace(/[úùüû]/g, "u")
       .replace(/[ñ]/g, "n");
  s = s.replace(/[^a-z0-9]+/g, "-");
  return s.replace(/^-+|-+$/g, "");
}
