/**
 * ==============================================================================================
 * SISTEMA AUTÓNOMO DE BUZÓN Y PUBLICACIÓN EN LA NUBE • TEATRO COAR AMAZONAS
 * ==============================================================================================
 * 
 * Este script se ejecuta en Google Apps Script (https://script.google.com) en los servidores
 * de Google de forma 100% gratuita y 24/7.
 * 
 * ¿QUÉ HACE ESTE SCRIPT?
 * 1. Monitorea la carpeta de Google Drive "Teatro_COAR_Buzon".
 * 2. Si encuentra un PDF en "01_Nuevos_Libretos_Para_Publicar":
 *    - Lo sube automáticamente al repositorio web en GitHub (public/libretos/).
 *    - Activa GitHub Actions para extraer metadatos (reparto, autor, sinopsis) y actualizar la web.
 *    - Mueve el PDF a "02_Libretos_Publicados_En_Web" y genera un RECIBO.txt.
 * 3. Si encuentra un archivo en "03_Dar_De_Baja_O_Eliminar":
 *    - Da de baja la obra, foto o promoción del portal web y elimina el archivo del servidor.
 *    - Mueve la solicitud a "Historial_Bajas" y genera un RECIBO_BAJA.txt.
 * 4. Si encuentra imágenes (.jpg, .png, .webp) en "04_Portadas_Y_Fotos_Obras":
 *    - Las sube a GitHub (public/img/obras/) donde se optimizan a <=1400px HD y se vinculan
 *      automáticamente a la portada o galería de escena de la obra correspondiente.
 * 5. Si encuentra imágenes (y .txt opcionales) en "05_Fotos_Promociones":
 *    - Las sube a GitHub (public/img/promos/) para actualizar o crear tarjetas de Promoción.
 * ==============================================================================================
 */

// CONFIGURACIÓN DE CONEXIÓN
const GITHUB_REPO = "tutuhola57-source/teatro-coar-amazonas";
// Token de acceso para la API de GitHub (en Google Drive ya viene pre-configurado en el archivo local)
const GITHUB_TOKEN = "PEGA_AQUI_TU_GITHUB_PERSONAL_ACCESS_TOKEN";
const GITHUB_BRANCH = "main";
const PARENT_FOLDER_NAME = "Teatro_COAR_Buzon";

const FOLDER_NUEVOS_NAME = "01_Nuevos_Libretos_Para_Publicar";
const FOLDER_PUBLICADOS_NAME = "02_Libretos_Publicados_En_Web";
const FOLDER_BAJAS_NAME = "03_Dar_De_Baja_O_Eliminar";
const FOLDER_PORTADAS_OBRAS_NAME = "04_Portadas_Y_Fotos_Obras";
const FOLDER_FOTOS_PROMOS_NAME = "05_Fotos_Promociones";

/**
 * Función principal de instalación. Ejecutar esta función una sola vez
 * para configurar el temporizador automático de 5 minutos y verificar carpetas.
 */
function instalarSistemaBuzon() {
  Logger.log("=== INICIANDO INSTALACIÓN DEL BUZÓN TEATRO COAR AMAZONAS ===");
  
  const carpetas = obtenerOCrearEstructuraCarpetas();
  Logger.log("✔ Estructura de 5 carpetas verificada en Google Drive.");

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
    Logger.log("✔ Disparador automático configurado: se ejecutará cada 5 minutos 24/7.");
  } else {
    Logger.log("ℹ El disparador automático de 5 minutos ya estaba activo.");
  }

  sincronizarBuzonTeatro();
  Logger.log("=== INSTALACIÓN COMPLETADA CON ÉXITO ===");
}

/**
 * Función que revisa las 5 carpetas y sincroniza con GitHub cada 5 minutos.
 */
function sincronizarBuzonTeatro() {
  Logger.log("[SYNC] Comprobando novedades en buzón de Google Drive: " + new Date().toLocaleString());
  const carpetas = obtenerOCrearEstructuraCarpetas();
  
  // 1. Procesar Solicitudes de Baja / Despublicación
  procesarBajasDrive(carpetas.bajas);

  // 2. Procesar Nuevas Publicaciones de Libretos PDF
  procesarNuevasPublicacionesDrive(carpetas.nuevos, carpetas.publicados);

  // 3. Procesar Portadas y Fotos de Escena de Obras
  procesarImagenesDrive(carpetas.portadasObras, "public/img/obras", "Portada / Escena de Obra", false);

  // 4. Procesar Fotos Grupales de Promociones
  procesarImagenesDrive(carpetas.fotosPromos, "public/img/promos", "Foto de Promoción / Elenco", true);
}

/**
 * Procesa los archivos que el asesor haya movido a '03_Dar_De_Baja_O_Eliminar'.
 */
function procesarBajasDrive(folderBajas) {
  const files = folderBajas.getFiles();
  let subfolderHistorial = null;
  const pendingFiles = [];
  const targetsToBaja = [];

  while (files.hasNext()) {
    const file = files.next();
    const fileName = file.getName();

    if (fileName.startsWith("RECIBO_") || 
        fileName.startsWith("ERROR_") ||
        fileName.startsWith("LEEME") || 
        fileName.startsWith(".") || 
        fileName.toLowerCase().endsWith(".ini")) {
      continue;
    }

    Logger.log("[BAJA] Solicitud detectada: " + fileName);
    
    const baseName = fileName.replace(/\.[^/.]+$/, "");
    const cleanTarget = baseName.replace(/^(baja|eliminar|quitar)[\-_\s]*/i, "").trim();
    const targetSlug = cleanSlug(cleanTarget);
    targetsToBaja.push(targetSlug);
    pendingFiles.push({ file: file, fileName: fileName, targetSlug: targetSlug });
  }

  if (targetsToBaja.length === 0) {
    return;
  }

  const dispatchOk = enviarDispatchAGitHub("drive_baja", { baja_target: targetsToBaja.join(",") });
  if (!dispatchOk) {
    Logger.log("❌ Error al enviar solicitud de baja a GitHub (posible token expirado). Los archivos no se movieron.");
    folderBajas.createFile(
      "ERROR_CONEXION_GITHUB.txt",
      "No se pudo conectar con GitHub para procesar la baja.\nVerifique que GITHUB_TOKEN en Google Apps Script no haya expirado.",
      MimeType.PLAIN_TEXT
    );
    return;
  }

  subfolderHistorial = obtenerOCrearSubcarpeta(folderBajas, "Historial_Bajas");
  const fechaHora = Utilities.formatDate(new Date(), "America/Lima", "yyyy-MM-dd HH:mm:ss");

  for (let i = 0; i < pendingFiles.length; i++) {
    const item = pendingFiles[i];
    item.file.moveTo(subfolderHistorial);

    const reciboContenido = 
      "============================================================\n" +
      "RECIBO DE BAJA / RETIRO • TEATRO COAR AMAZONAS\n" +
      "============================================================\n" +
      "Fecha y Hora: " + fechaHora + " (Hora Perú)\n" +
      "Estado: RETIRADO DE CARTELERA / SERVIDOR CON ÉXITO ✔\n\n" +
      "DATOS DE LA SOLICITUD:\n" +
      "- Archivo retirado: " + item.fileName + "\n" +
      "- Identificador procesado: " + item.targetSlug + "\n\n" +
      "El elemento ha sido removido del portal público en internet.\n" +
      "El cambio se refleja en la web en aproximadamente 60 segundos.\n" +
      "============================================================\n";

    folderBajas.createFile("RECIBO_BAJA_" + item.targetSlug + ".txt", reciboContenido, MimeType.PLAIN_TEXT);
    Logger.log("✔ Recibo de baja emitido para: " + item.targetSlug);
  }
}

/**
 * Procesa los archivos PDF subidos a '01_Nuevos_Libretos_Para_Publicar'.
 */
function procesarNuevasPublicacionesDrive(folderNuevos, folderPublicados) {
  const files = folderNuevos.getFiles();

  while (files.hasNext()) {
    const file = files.next();
    const fileName = file.getName();

    if (!fileName.toLowerCase().endsWith(".pdf")) {
      continue;
    }

    Logger.log("[NUEVA OBRA] Libreto PDF detectado: " + fileName);
    const baseName = fileName.replace(/\.pdf$/i, "");
    const slug = cleanSlug(baseName);
    const gitHubFilePath = "public/libretos/" + slug + ".pdf";

    const blob = file.getBlob();
    const subidaOk = subirArchivoAGitHub(gitHubFilePath, blob, "feat(libretos): auto-upload " + fileName + " from Drive Buzon");

    if (subidaOk) {
      file.moveTo(folderPublicados);

      const fechaHora = Utilities.formatDate(new Date(), "America/Lima", "yyyy-MM-dd HH:mm:ss");
      const urlPortal = "https://tutuhola57-source.github.io/teatro-coar-amazonas/";
      const urlLibreto = "https://tutuhola57-source.github.io/teatro-coar-amazonas/libretos/" + slug + ".pdf";

      const reciboContenido = 
        "============================================================\n" +
        "RECIBO DE PUBLICACIÓN AUTOMÁTICA EN WEB • TEATRO COAR AMAZONAS\n" +
        "============================================================\n" +
        "Fecha y Hora: " + fechaHora + " (Hora Perú)\n" +
        "Estado: LIBRETO RECIBIDO Y PUBLICADO EN LÍNEA ✔\n\n" +
        "DATOS DE LA PUBLICACIÓN:\n" +
        "- Archivo original: " + fileName + "\n" +
        "- Identificador web: " + slug + "\n\n" +
        "ENLACES OFICIALES DISPONIBLES:\n" +
        "• Portal Web del Taller: " + urlPortal + "\n" +
        "• Descarga directa del PDF: " + urlLibreto + "\n\n" +
        "La cartelera digital se actualiza automáticamente en ~60 segundos.\n" +
        "============================================================\n";

      folderPublicados.createFile("RECIBO_" + slug + ".txt", reciboContenido, MimeType.PLAIN_TEXT);
      Logger.log("✔ Libreto publicado y recibo generado para: " + fileName);
    } else {
      Logger.log("❌ Error al subir " + fileName + " a GitHub. Se reintentará en la siguiente ejecución.");
    }
  }
}

/**
 * Procesa imágenes (.jpg, .jpeg, .png, .webp) y descripciones (.txt opcional)
 * desde las carpetas 04_Portadas_Y_Fotos_Obras y 05_Fotos_Promociones.
 */
function procesarImagenesDrive(folderOrigen, githubBaseDir, tipoLabel, permitirTxt) {
  const files = folderOrigen.getFiles();
  let folderPublicadas = null;

  while (files.hasNext()) {
    const file = files.next();
    const fileName = file.getName();
    const lowerName = fileName.toLowerCase();

    if (fileName.startsWith("RECIBO_") || 
        fileName.startsWith("LEEME") || 
        fileName.startsWith(".") || 
        lowerName.endsWith(".ini")) {
      continue;
    }

    const esImagen = lowerName.endsWith(".jpg") || lowerName.endsWith(".jpeg") || lowerName.endsWith(".png") || lowerName.endsWith(".webp");
    const esTxt = permitirTxt && lowerName.endsWith(".txt");

    if (!esImagen && !esTxt) {
      continue;
    }

    const extMatch = fileName.match(/(\.[^/.]+)$/);
    const ext = extMatch ? extMatch[1].toLowerCase() : ".jpg";
    const baseName = fileName.replace(/\.[^/.]+$/, "");
    const slug = cleanSlug(baseName);
    const gitHubFilePath = githubBaseDir + "/" + slug + ext;

    Logger.log("[IMAGEN] Detectado (" + tipoLabel + "): " + fileName + " -> " + gitHubFilePath);
    const blob = file.getBlob();
    const subidaOk = subirArchivoAGitHub(gitHubFilePath, blob, "feat(img): auto-upload " + slug + ext + " from Drive Buzon");

    if (subidaOk) {
      if (!folderPublicadas) {
        folderPublicadas = obtenerOCrearSubcarpeta(folderOrigen, "Publicadas");
      }
      file.moveTo(folderPublicadas);

      if (esImagen) {
        const fechaHora = Utilities.formatDate(new Date(), "America/Lima", "yyyy-MM-dd HH:mm:ss");
        const reciboContenido = 
          "============================================================\n" +
          "RECIBO DE IMAGEN PUBLICADA • TEATRO COAR AMAZONAS\n" +
          "============================================================\n" +
          "Fecha y Hora: " + fechaHora + " (Hora Perú)\n" +
          "Categoría: " + tipoLabel + "\n" +
          "Estado: OPTIMIZADA A HD Y PUBLICADA EN WEB ✔\n\n" +
          "- Archivo original: " + fileName + "\n" +
          "- Ruta en web: " + gitHubFilePath.replace("public/", "") + "\n\n" +
          "La imagen aparecerá automáticamente en el portal web en ~60 segundos.\n" +
          "============================================================\n";

        folderPublicadas.createFile("RECIBO_" + slug + ".txt", reciboContenido, MimeType.PLAIN_TEXT);
      }
      Logger.log("✔ Imagen procesada y archivada en Publicadas: " + fileName);
    } else {
      Logger.log("❌ Error al subir imagen " + fileName + " a GitHub.");
    }
  }
}

/**
 * Sube o actualiza un archivo binario en GitHub mediante la REST API.
 */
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
      const fileInfo = JSON.parse(getResponse.getContentText());
      existingSha = fileInfo.sha;
    }
  } catch (e) {
    Logger.log("Aviso al verificar archivo existente: " + e.toString());
  }

  const payload = {
    message: commitMessage,
    content: Utilities.base64Encode(fileBlob.getBytes()),
    branch: GITHUB_BRANCH
  };
  if (existingSha) {
    payload.sha = existingSha;
  }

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
    if (code === 200 || code === 201) {
      Logger.log("✔ Archivo subido con éxito a GitHub: " + pathInRepo);
      return true;
    } else {
      Logger.log("❌ Error GitHub API (HTTP " + code + "): " + putResponse.getContentText());
      return false;
    }
  } catch (err) {
    Logger.log("❌ Excepción al subir a GitHub: " + err.toString());
    return false;
  }
}

/**
 * Emite un evento repository_dispatch para activar los flujos de GitHub Actions.
 */
function enviarDispatchAGitHub(eventType, clientPayload) {
  const url = "https://api.github.com/repos/" + GITHUB_REPO + "/dispatches";
  const payload = {
    event_type: eventType,
    client_payload: clientPayload || {}
  };

  try {
    const response = UrlFetchApp.fetch(url, {
      method: "post",
      contentType: "application/json",
      headers: {
        "Authorization": "Bearer " + GITHUB_TOKEN,
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "TeatroCOAR-GoogleAppsScript"
      },
      payload: JSON.stringify(payload),
      muteHttpExceptions: true
    });

    const code = response.getResponseCode();
    if (code === 204) {
      Logger.log("✔ Evento '" + eventType + "' enviado con éxito a GitHub Actions.");
      return true;
    } else {
      Logger.log("Aviso al enviar dispatch (HTTP " + code + "): " + response.getContentText());
      return false;
    }
  } catch (err) {
    Logger.log("Aviso en enviarDispatchAGitHub: " + err.toString());
    return false;
  }
}

/**
 * Localiza o crea la estructura de 5 carpetas en Google Drive.
 */
function obtenerOCrearEstructuraCarpetas() {
  let rootFolder = null;
  const roots = DriveApp.getFoldersByName(PARENT_FOLDER_NAME);
  if (roots.hasNext()) {
    rootFolder = roots.next();
  } else {
    rootFolder = DriveApp.createFolder(PARENT_FOLDER_NAME);
  }

  return {
    root: rootFolder,
    nuevos: obtenerOCrearSubcarpeta(rootFolder, FOLDER_NUEVOS_NAME),
    publicados: obtenerOCrearSubcarpeta(rootFolder, FOLDER_PUBLICADOS_NAME),
    bajas: obtenerOCrearSubcarpeta(rootFolder, FOLDER_BAJAS_NAME),
    portadasObras: obtenerOCrearSubcarpeta(rootFolder, FOLDER_PORTADAS_OBRAS_NAME),
    fotosPromos: obtenerOCrearSubcarpeta(rootFolder, FOLDER_FOTOS_PROMOS_NAME)
  };
}

function obtenerOCrearSubcarpeta(parentFolder, subfolderName) {
  const folders = parentFolder.getFoldersByName(subfolderName);
  if (folders.hasNext()) {
    return folders.next();
  }
  return parentFolder.createFolder(subfolderName);
}

/**
 * Normaliza cadenas de texto en un slug limpio URL-friendly.
 */
function cleanSlug(text) {
  if (!text) return "obra-" + new Date().getTime();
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
