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
 * 3 CARPETAS ESPEJO:
 * 1. 01_Obras_Y_Libretos_PDF      -> PDFs de libretos (incluyen sus fotos/escenas adentro)
 * 2. 03_Fotos_Promociones         -> Subcarpetas por elenco (ej. 2026_Elenco_4to/ con N fotos)
 * 3. 04_Banners_Y_Retrato_Asesor  -> banner-principal.* y retrato-asesor.*
 * ==============================================================================================
 */

// CONFIGURACIÓN DE CONEXIÓN (El token se lee de Propiedades de secuencia de comandos: GITHUB_TOKEN)
const GITHUB_REPO = "tutuhola57-source/teatro-coar-amazonas";
const GITHUB_BRANCH = "main";
const PARENT_FOLDER_NAME = "Teatro_COAR_Buzon";

const FOLDER_PDFS = "01_Obras_Y_Libretos_PDF";
const FOLDER_PROMOS = "03_Fotos_Promociones";
const FOLDER_IDENTIDAD = "04_Banners_Y_Retrato_Asesor";

const STATE_PROPERTY_KEY = "MIRROR_STATE_V3";
const TOKEN_PROPERTY_KEY = "GITHUB_TOKEN";
const MAX_BLOB_BYTES = 45 * 1024 * 1024; // 45 MB (límite seguro de UrlFetchApp)

/**
 * Obtiene el token de GitHub almacenado de forma segura en ScriptProperties.
 */
function getGitHubToken() {
  const token = PropertiesService.getScriptProperties().getProperty(TOKEN_PROPERTY_KEY);
  if (!token || !token.trim()) {
    throw new Error(
      "Falta configurar GITHUB_TOKEN. Ve a Configuración del proyecto -> Propiedades de secuencia de comandos y agrega GITHUB_TOKEN."
    );
  }
  return token.trim();
}

/**
 * Ejecutar esta función UNA SOLA VEZ al instalar o migrar al modelo Espejo.
 * Configura el disparador de 5 minutos, verifica las 3 carpetas e inicializa el estado.
 */
function instalarSistemaBuzon() {
  Logger.log("=== INICIANDO INSTALACIÓN ESPEJO • TEATRO COAR AMAZONAS ===");
  getGitHubToken(); // Valida que el token exista antes de continuar

  const carpetas = obtenerOCrearEstructuraEspejo();
  Logger.log("✔ Estructura de 3 Carpetas Espejo verificada en Google Drive.");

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

  forzarSincronizacionCompleta();
  Logger.log("=== INSTALACIÓN ESPEJO COMPLETADA CON ÉXITO ===");
}

/**
 * Reconstruye el estado comparando Drive vs GitHub y ejecuta una sincronización completa
 * (incluyendo limpieza de archivos huérfanos en GitHub que ya no existen en Drive).
 */
function forzarSincronizacionCompleta() {
  Logger.log("=== INICIANDO RECONCILIACIÓN COMPLETA DRIVE <-> GITHUB ===");
  const carpetas = obtenerOCrearEstructuraEspejo();
  bootstrapEstadoDesdeGitHub(carpetas);
  sincronizarBuzonTeatro();
}

/**
 * Función principal ejecutada cada 5 minutos por Google Apps Script.
 */
function sincronizarBuzonTeatro() {
  Logger.log("[MIRROR SYNC] Verificando estado en Drive: " + new Date().toLocaleString("es-PE"));
  const token = getGitHubToken();
  const carpetas = obtenerOCrearEstructuraEspejo();
  const props = PropertiesService.getScriptProperties();

  let state = {};
  const rawState = props.getProperty(STATE_PROPERTY_KEY);
  if (rawState) {
    try {
      state = JSON.parse(rawState);
    } catch (e) {
      state = bootstrapEstadoDesdeGitHub(carpetas);
    }
  } else {
    state = bootstrapEstadoDesdeGitHub(carpetas);
  }

  // 1. Escanear estado actual de las 3 carpetas en Drive
  const current = {};
  escanearCarpetaPlana(carpetas.pdfs, "libretos", [".pdf"], current);
  escanearCarpetaPromos(carpetas.promos, current);
  escanearCarpetaPlana(carpetas.identidad, "identidad", [".jpg", ".jpeg", ".png", ".webp"], current);

  let hubChanges = false;
  const newState = {};
  const pendingUploads = [];

  // 2. Detectar archivos NUEVOS o MODIFICADOS -> Agrupar para commit atómico en GitHub
  const currentKeys = Object.keys(current);
  for (let i = 0; i < currentKeys.length; i++) {
    const key = currentKeys[i];
    const item = current[key];
    const prev = state[key];

    if (!prev || prev.updatedMs !== item.updatedMs || prev.fileId !== item.fileId) {
      const sizeBytes = item.file.getSize();
      if (sizeBytes > MAX_BLOB_BYTES) {
        Logger.log("⚠ [OMITIDO POR TAMAÑO] " + key + " pesa " + Math.round(sizeBytes / (1024 * 1024)) + " MB (máx 45 MB).");
        if (prev) newState[key] = prev;
        continue;
      }
      Logger.log("[UPSTREAM] Encolado para subida: " + key);
      pendingUploads.push({ key: key, item: item, prev: prev });
    } else {
      newState[key] = prev;
    }
  }

  if (pendingUploads.length > 0) {
    const commitMsg =
      pendingUploads.length === 1
        ? "feat(mirror): sync " + pendingUploads[0].key + " from Drive"
        : "feat(mirror): sync " + pendingUploads.length + " files from Drive";

    const batchOk = subirLoteAtomicoAGitHub(pendingUploads, commitMsg, token);
    if (batchOk) {
      for (let i = 0; i < pendingUploads.length; i++) {
        const u = pendingUploads[i];
        newState[u.key] = { fileId: u.item.fileId, updatedMs: u.item.updatedMs };
      }
      hubChanges = true;
      Logger.log("✔ Commit atómico publicado en GitHub (" + pendingUploads.length + " archivo(s)).");
    } else {
      // Conservar estado previo para reintentar en el siguiente ciclo
      for (let i = 0; i < pendingUploads.length; i++) {
        const u = pendingUploads[i];
        if (u.prev) newState[u.key] = u.prev;
      }
    }
  }

  // 3. Detectar archivos o subcarpetas ELIMINADOS de Drive (con Guardia Anti-Wipe)
  const scopes = ["libretos", "promos", "identidad"];
  const rawRemovedKeys = [];

  for (let s = 0; s < scopes.length; s++) {
    const scope = scopes[s];
    const prevInScope = Object.keys(state).filter(function (k) {
      return k.indexOf(scope + "/") === 0;
    });
    const currInScope = currentKeys.filter(function (k) {
      return k.indexOf(scope + "/") === 0;
    });

    if (scope === "promos") {
      const prevFolders = obtenerSlugsCarpetasPromo(prevInScope);
      const currFolders = obtenerSlugsCarpetasPromo(currInScope);
      if (prevFolders.length >= 3 && currFolders.length === 0) {
        Logger.log("⚠ [ANTI-WIPE] 'promos' reportó 0 carpetas teniendo " + prevFolders.length + " previas. Baja bloqueada.");
        for (let p = 0; p < prevInScope.length; p++) {
          newState[prevInScope[p]] = state[prevInScope[p]];
        }
        continue;
      }
    } else if (prevInScope.length >= 3 && currInScope.length === 0) {
      Logger.log("⚠ [ANTI-WIPE] La carpeta '" + scope + "' reportó 0 archivos teniendo " + prevInScope.length + " previos. Baja bloqueada.");
      for (let p = 0; p < prevInScope.length; p++) {
        newState[prevInScope[p]] = state[prevInScope[p]];
      }
      continue;
    }

    for (let p = 0; p < prevInScope.length; p++) {
      const k = prevInScope[p];
      if (!current[k]) {
        Logger.log("[BAJA DETECTADA] Eliminado en Drive: " + k);
        rawRemovedKeys.push(k);
      }
    }
  }

  if (rawRemovedKeys.length > 0) {
    // Si se subió un lote en este mismo ciclo, esperar 2s antes del repository_dispatch
    if (pendingUploads.length > 0) {
      Utilities.sleep(2000);
    }

    const bajaTargets = compactarTargetsBaja(rawRemovedKeys, currentKeys);
    const dispatchOk = enviarDispatchAGitHub("drive_baja", { baja_target: bajaTargets.join(",") }, token);
    if (dispatchOk) {
      hubChanges = true;
      Logger.log("✔ Baja atómica enviada a GitHub para: " + bajaTargets.join(", "));
    } else {
      // Conservar claves en state para reintentar si falló la red/token
      for (let r = 0; r < rawRemovedKeys.length; r++) {
        const rk = rawRemovedKeys[r];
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
 * Extrae lista única de slugs de subcarpetas en claves 'promos/<slug>/<archivo>'.
 */
function obtenerSlugsCarpetasPromo(keys) {
  const seen = {};
  for (let i = 0; i < keys.length; i++) {
    const parts = keys[i].split("/");
    if (parts.length >= 3) {
      seen[parts[1]] = true;
    }
  }
  return Object.keys(seen);
}

/**
 * Si una subcarpeta entera de promoción fue borrada, envía 'promos/<slug>'
 * en lugar de listar cada archivo individualmente.
 */
function compactarTargetsBaja(removedKeys, activeKeys) {
  const activePromoFolders = {};
  for (let i = 0; i < activeKeys.length; i++) {
    const parts = activeKeys[i].split("/");
    if (parts[0] === "promos" && parts.length >= 3) {
      activePromoFolders[parts[1]] = true;
    }
  }

  const collapsedFolders = {};
  const targets = [];
  for (let i = 0; i < removedKeys.length; i++) {
    const k = removedKeys[i];
    const parts = k.split("/");
    if (parts[0] === "promos" && parts.length >= 3 && !activePromoFolders[parts[1]]) {
      const folderTarget = "promos/" + parts[1];
      if (!collapsedFolders[folderTarget]) {
        collapsedFolders[folderTarget] = true;
        targets.push(folderTarget);
      }
    } else {
      targets.push(k);
    }
  }
  return targets;
}

/**
 * Escanea una carpeta plana (01 o 04) deduplicando por slug (incluso si cambia la extensión)
 * y conservando el archivo más reciente.
 */
function escanearCarpetaPlana(folder, scope, allowedExts, outMap) {
  const bestBySlug = {};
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
    const updatedMs = file.getLastUpdated().getTime();

    if (!bestBySlug[slug] || updatedMs > bestBySlug[slug].updatedMs) {
      const githubPrefix = scope === "libretos" ? "public/libretos/" : "public/img/" + scope + "/";
      bestBySlug[slug] = {
        key: scope + "/" + slug + ext,
        file: file,
        fileId: file.getId(),
        updatedMs: updatedMs,
        githubPath: githubPrefix + slug + ext
      };
    }
  }

  const slugs = Object.keys(bestBySlug);
  for (let i = 0; i < slugs.length; i++) {
    const entry = bestBySlug[slugs[i]];
    outMap[entry.key] = {
      file: entry.file,
      fileId: entry.fileId,
      updatedMs: entry.updatedMs,
      githubPath: entry.githubPath
    };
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
 * Inicializa PropertiesService comparando Drive contra GitHub.
 * Registra archivos coincidentes y marca como huérfanos aquellos que siguen en GitHub
 * pero ya fueron borrados de Drive para que sincronizarBuzonTeatro() los limpie.
 */
function bootstrapEstadoDesdeGitHub(carpetas) {
  const token = getGitHubToken();
  const current = {};
  escanearCarpetaPlana(carpetas.pdfs, "libretos", [".pdf"], current);
  escanearCarpetaPromos(carpetas.promos, current);
  escanearCarpetaPlana(carpetas.identidad, "identidad", [".jpg", ".jpeg", ".png", ".webp"], current);

  const githubFiles = {};
  listarArchivosGitHub("public/libretos", githubFiles, token);
  listarArchivosGitHub("public/img/promos", githubFiles, token);
  listarArchivosGitHub("public/img/identidad", githubFiles, token);

  const seeded = {};
  const keys = Object.keys(current);
  for (let i = 0; i < keys.length; i++) {
    const k = keys[i];
    if (githubFiles[current[k].githubPath]) {
      seeded[k] = { fileId: current[k].fileId, updatedMs: current[k].updatedMs };
    }
  }

  // Marcar archivos presentes en GitHub que ya no existen en Drive
  const ghPaths = Object.keys(githubFiles);
  let orphanCount = 0;
  for (let i = 0; i < ghPaths.length; i++) {
    const ghPath = ghPaths[i];
    const mirrorKey = githubPathToMirrorKey(ghPath);
    if (mirrorKey && !current[mirrorKey]) {
      seeded[mirrorKey] = { fileId: "ORPHAN_IN_GITHUB", updatedMs: 0 };
      orphanCount++;
    }
  }

  PropertiesService.getScriptProperties().setProperty(STATE_PROPERTY_KEY, JSON.stringify(seeded));
  Logger.log(
    "✔ Bootstrap completado: " +
      Object.keys(seeded).length +
      " entrada(s) indexadas (" +
      orphanCount +
      " huérfano(s) detectado(s) para baja)."
  );
  return seeded;
}

/**
 * Convierte una ruta de GitHub ('public/libretos/foo.pdf') en clave espejo ('libretos/foo.pdf').
 */
function githubPathToMirrorKey(ghPath) {
  if (ghPath.indexOf("public/libretos/") === 0) {
    return "libretos/" + ghPath.substring("public/libretos/".length);
  }
  if (ghPath.indexOf("public/img/promos/") === 0) {
    return "promos/" + ghPath.substring("public/img/promos/".length);
  }
  if (ghPath.indexOf("public/img/identidad/") === 0) {
    return "identidad/" + ghPath.substring("public/img/identidad/".length);
  }
  return null;
}

function listarArchivosGitHub(pathInRepo, outSet, token) {
  const encodedPath = pathInRepo.split("/").map(encodeURIComponent).join("/");
  const url = "https://api.github.com/repos/" + GITHUB_REPO + "/contents/" + encodedPath + "?ref=" + GITHUB_BRANCH;
  try {
    const resp = UrlFetchApp.fetch(url, {
      method: "get",
      headers: {
        Authorization: "Bearer " + token,
        Accept: "application/vnd.github.v3+json",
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
        listarArchivosGitHub(entries[i].path, outSet, token);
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
    activeKeys
      .slice()
      .sort()
      .map(function (k) {
        return "✔ " + k;
      })
      .join("\n") +
    "\n";

  const existing = rootFolder.getFilesByName("ESTADO_WEB_Y_ENLACES.txt");
  if (existing.hasNext()) {
    existing.next().setContent(contenido);
  } else {
    rootFolder.createFile("ESTADO_WEB_Y_ENLACES.txt", contenido, MimeType.PLAIN_TEXT);
  }
}

/**
 * Sube múltiples archivos en un único commit atómico usando la Git Data API de GitHub
 * (Blobs -> Tree -> Commit -> Update Ref), evitando múltiples builds en paralelo.
 */
function subirLoteAtomicoAGitHub(uploads, commitMessage, token) {
  const headers = {
    Authorization: "Bearer " + token,
    Accept: "application/vnd.github.v3+json",
    "User-Agent": "TeatroCOAR-GoogleAppsScript"
  };

  try {
    // 1. Crear blobs en GitHub para cada archivo
    const treeEntries = [];
    for (let i = 0; i < uploads.length; i++) {
      const u = uploads[i];
      const blobUrl = "https://api.github.com/repos/" + GITHUB_REPO + "/git/blobs";
      const blobResp = UrlFetchApp.fetch(blobUrl, {
        method: "post",
        contentType: "application/json",
        headers: headers,
        payload: JSON.stringify({
          content: Utilities.base64Encode(u.item.file.getBlob().getBytes()),
          encoding: "base64"
        }),
        muteHttpExceptions: true
      });
      if (blobResp.getResponseCode() !== 201) {
        Logger.log("❌ Error creando blob para " + u.key + ": HTTP " + blobResp.getResponseCode());
        return false;
      }
      const blobSha = JSON.parse(blobResp.getContentText()).sha;
      treeEntries.push({
        path: u.item.githubPath,
        mode: "100644",
        type: "blob",
        sha: blobSha
      });
    }

    // 2. Obtener HEAD actual y crear Tree + Commit (con 1 reintento ante colisión de push)
    for (let attempt = 1; attempt <= 2; attempt++) {
      const refUrl = "https://api.github.com/repos/" + GITHUB_REPO + "/git/ref/heads/" + GITHUB_BRANCH;
      const refResp = UrlFetchApp.fetch(refUrl, { method: "get", headers: headers, muteHttpExceptions: true });
      if (refResp.getResponseCode() !== 200) {
        Logger.log("❌ Error leyendo ref HEAD: HTTP " + refResp.getResponseCode());
        return false;
      }
      const baseCommitSha = JSON.parse(refResp.getContentText()).object.sha;

      const commitGetUrl = "https://api.github.com/repos/" + GITHUB_REPO + "/git/commits/" + baseCommitSha;
      const commitGetResp = UrlFetchApp.fetch(commitGetUrl, { method: "get", headers: headers, muteHttpExceptions: true });
      if (commitGetResp.getResponseCode() !== 200) return false;
      const baseTreeSha = JSON.parse(commitGetResp.getContentText()).tree.sha;

      const treeUrl = "https://api.github.com/repos/" + GITHUB_REPO + "/git/trees";
      const treeResp = UrlFetchApp.fetch(treeUrl, {
        method: "post",
        contentType: "application/json",
        headers: headers,
        payload: JSON.stringify({
          base_tree: baseTreeSha,
          tree: treeEntries
        }),
        muteHttpExceptions: true
      });
      if (treeResp.getResponseCode() !== 201) {
        Logger.log("❌ Error creando git tree: HTTP " + treeResp.getResponseCode());
        return false;
      }
      const newTreeSha = JSON.parse(treeResp.getContentText()).sha;

      const commitPostUrl = "https://api.github.com/repos/" + GITHUB_REPO + "/git/commits";
      const commitPostResp = UrlFetchApp.fetch(commitPostUrl, {
        method: "post",
        contentType: "application/json",
        headers: headers,
        payload: JSON.stringify({
          message: commitMessage,
          tree: newTreeSha,
          parents: [baseCommitSha]
        }),
        muteHttpExceptions: true
      });
      if (commitPostResp.getResponseCode() !== 201) {
        Logger.log("❌ Error creando commit: HTTP " + commitPostResp.getResponseCode());
        return false;
      }
      const newCommitSha = JSON.parse(commitPostResp.getContentText()).sha;

      const patchResp = UrlFetchApp.fetch(refUrl, {
        method: "patch",
        contentType: "application/json",
        headers: headers,
        payload: JSON.stringify({
          sha: newCommitSha,
          force: false
        }),
        muteHttpExceptions: true
      });

      const patchCode = patchResp.getResponseCode();
      if (patchCode === 200) {
        return true;
      }
      Logger.log("⚠ Colisión al actualizar ref (intento " + attempt + "): HTTP " + patchCode);
      Utilities.sleep(1500);
    }

    return false;
  } catch (err) {
    Logger.log("❌ Excepción subirLoteAtomicoAGitHub: " + err.toString());
    return false;
  }
}

function enviarDispatchAGitHub(eventType, clientPayload, token) {
  const url = "https://api.github.com/repos/" + GITHUB_REPO + "/dispatches";
  try {
    const response = UrlFetchApp.fetch(url, {
      method: "post",
      contentType: "application/json",
      headers: {
        Authorization: "Bearer " + token,
        Accept: "application/vnd.github.v3+json",
        "User-Agent": "TeatroCOAR-GoogleAppsScript"
      },
      payload: JSON.stringify({ event_type: eventType, client_payload: clientPayload || {} }),
      muteHttpExceptions: true
    });
    return response.getResponseCode() === 204;
  } catch (err) {
    Logger.log("❌ Excepción enviarDispatchAGitHub: " + err.toString());
    return false;
  }
}

function obtenerOCrearEstructuraEspejo() {
  const roots = DriveApp.getFoldersByName(PARENT_FOLDER_NAME);
  const rootFolder = roots.hasNext() ? roots.next() : DriveApp.createFolder(PARENT_FOLDER_NAME);

  return {
    root: rootFolder,
    pdfs: obtenerOCrearSubcarpeta(rootFolder, FOLDER_PDFS),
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
  s = s
    .replace(/[áàäâ]/g, "a")
    .replace(/[éèëê]/g, "e")
    .replace(/[íìïî]/g, "i")
    .replace(/[óòöô]/g, "o")
    .replace(/[úùüû]/g, "u")
    .replace(/[ñ]/g, "n");
  s = s.replace(/[^a-z0-9]+/g, "-");
  return s.replace(/^-+|-+$/g, "");
}
