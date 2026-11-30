const el=id=>document.getElementById(id);
let tabs=new Map(), workerOnline=false;
let currentTab=null;
let preview=null, previewVersion=0;
const draftErrors = {
  tab_closed_or_changed:"Ziel-Tab wurde geschlossen oder der Chat gewechselt.",
  chat_not_enabled:"Der Ziel-Chat ist nicht synchronisiert.",
  document_changed:"Der Ziel-Tab wurde neu geladen. Bitte einen neuen Entwurf anlegen.",
  origin_unavailable:"Die ursprüngliche Nachricht ist im Ziel-Tab nicht mehr verfügbar.",
  origin_message_changed:"Die ursprüngliche Nachricht wurde geändert oder ist nicht mehr sichtbar.",
  draft_not_current:"Der Entwurf ist nicht mehr zur Freigabe verfügbar.",
  generation_active:"ChatGPT schreibt gerade. Bitte warten.",
  composer_unavailable:"Das Eingabefeld wurde nicht gefunden oder hat sich geändert.",
  composer_not_empty:"Im Ziel-Chat steht bereits Text im Eingabefeld.",
  send_unavailable:"Die Schaltfläche zum Senden ist nicht verfügbar.",
  possible_secret:"Der Text enthält ein Muster für Zugangsdaten.",
  confirmation_missing:"Kein neuer passender Chatbeitrag sichtbar. Bitte den Ziel-Chat vor einem neuen Versuch prüfen.",
  delivery_uncertain:"Versandstatus unklar. Bitte den Ziel-Chat vor einem neuen Versuch prüfen.",
};
async function send(msg) {
  const result=await chrome.runtime.sendMessage(msg);
  if (!result?.ok) throw Error(result?.error||"Fehler");
  return result;
}
function selected() {
  return tabs.get(el("chat-tabs").value) || null;
}
function updateSelection() {
  const tab=selected();
  clearPreview();
  el("draft-load").disabled=!tab?.enabled || !workerOnline;
  el("toggle").disabled=!tab || (!workerOnline && !tab.enabled);
  el("sync-now").disabled=!tab?.enabled || !workerOnline;
  el("toggle").textContent=tab?.enabled?"Deaktivieren":"Aktivieren";
  el("detail").textContent=tab
    ? "Chat "+tab.conversation_id.slice(0,12)+"… | Tab "+tab.tab_id
    : "Bitte einen offenen ChatGPT-Tab auswählen";
  const sync=tab?.sync;
  el("sync-status").textContent=!tab?.enabled ? "Überwachung nicht aktiv" :
    !sync ? "Aktiviert, aber noch keine bestätigte Synchronisierung" :
    sync.status==="synced" ?
      "Synchronisiert: "+sync.messageCount+" Nachrichten | "+sync.at+"\n"+
      (sync.captureState==="tracking" ? "Automatische Analyse: Beobachtung aktiv" :
       sync.captureState==="cancelled" ? "Automatische Analyse: Antwort abgebrochen" :
       "Automatische Analyse: Dokument noch nicht zur Beobachtung bereit") :
    sync.status==="content_script_not_loaded" ?
      "Content-Script fehlt in diesem Tab. ChatGPT-Tab einmal neu laden, dann 'Jetzt synchronisieren'." :
    sync.status==="transfer_error" ?
      "Übertragung fehlgeschlagen: "+(sync.error||"unbekannt") :
    "Synchronisierung: "+sync.status+(sync.error?" | "+sync.error:"");
}
function clearPreview() {
  previewVersion++;
  preview=null;
  el("draft-preview").hidden=true;
  el("draft-text").value="";
  el("draft-status").textContent="";
}
async function refresh() {
  el("activate-current-tab").disabled=true;
  try {
    const [response, activeTabs]=await Promise.all([
      send({type:"ACTIVE_GET"}),
      chrome.tabs.query({active:true,currentWindow:true})
    ]);
    workerOnline=response.connected===true;
    const problem=response.connectionError;
    el("connection").textContent=workerOnline?"Worker verbunden":
      !response.tokenSaved?"Token fehlt. Bitte aus PySide6 kopieren.":
      problem==="worker_http_401"?"Token ungültig oder GUI neu gestartet.":
      problem==="worker_extension_id_mismatch"?"Erweiterungs-ID stimmt nicht mit GUI überein.":
      problem==="worker_http_403"?"HTTP 403: Anfrage durch Origin-Prüfung abgelehnt. GUI-ID und laufenden Prozess auf Port 8766 prüfen.":
      "Worker nicht erreichbar: "+(problem||"Unbekannter Fehler");
    el("extension-id").textContent="Erweiterungs-ID: "+String(response.extensionId||chrome.runtime.id);
    const previous=el("chat-tabs").value;
    tabs=new Map();
    const select=el("chat-tabs");
    select.replaceChildren();
    const placeholder=document.createElement("option");
    placeholder.value="";
    placeholder.textContent="ChatGPT-Chat auswählen";
    select.append(placeholder);
    for(const tab of response.tabs||[]) {
      const key=String(tab.tab_id);
      tabs.set(key,tab);
      const item=document.createElement("option");
      item.value=key;
      item.textContent=(tab.enabled?"[Überwacht] ":"")+
        tab.title+" (Tab "+key+")";
      select.append(item);
    }
    currentTab=tabs.get(String(activeTabs[0]?.id)) || null;
    el("activate-current-tab").disabled=!workerOnline || !currentTab || currentTab.enabled;
    el("activate-current-tab").textContent=currentTab?.enabled?"Dieser Tab ist aktiv":"Diesen Tab aktivieren";
    if(tabs.has(previous)) select.value=previous;
    else if(currentTab) select.value=String(currentTab.tab_id);
    else if(tabs.size===1) select.value=[...tabs.keys()][0];
    else select.value="";
    if(!tabs.size) {
      el("detail").textContent="Keine offenen ChatGPT-Konversationen gefunden. "+
        "Ein Chat muss eine /c/...-Adresse haben.";
    } else updateSelection();
    el("toggle").disabled=!selected() || (!workerOnline && !selected().enabled);
    if(!tabs.size) el("toggle").disabled=true;
    el("status").textContent=(response.tabs||[]).length+" geöffnete ChatGPT-Chats";
  } catch(e) {
    workerOnline=false;
    el("toggle").disabled=true;
    el("status").textContent="Fehler bei der Tab-Abfrage: "+String(e.message||e);
  }
}
el("activate-current-tab").addEventListener("click",async()=>{
  const tab=currentTab;
  if(!tab || tab.enabled) return;
  el("activate-current-tab").disabled=true;
  try {
    const [active]=await chrome.tabs.query({active:true,currentWindow:true});
    if(active?.id!==tab.tab_id) throw Error("Der aktive Tab hat gewechselt.");
    await send({type:"ACTIVE_ENABLE",tab_id:tab.tab_id,conversation_id:tab.conversation_id});
    await refresh();
  } catch(e) {
    await refresh();
    el("status").textContent=String(e.message||e);
  }
});
el("chat-tabs").addEventListener("change",updateSelection);
el("reload-tabs").addEventListener("click",refresh);
el("save").addEventListener("click",async()=>{
  try {
    await send({type:"ACTIVE_SET_TOKEN",token:el("token").value.trim()});
    el("token").value="";
    await refresh();
  } catch(e) {el("status").textContent=String(e.message||e);}
});
el("sync-now").addEventListener("click",async()=>{
  try {
    const tab=selected();
    if(!tab)throw Error("Bitte Chat auswählen");
    const result=await send({type:"ACTIVE_SYNC_NOW",
      tab_id:tab.tab_id,conversation_id:tab.conversation_id});
    await refresh();
    el("status").textContent="Synchronisierung: "+(result.sync?.status||"unbekannt");
  }catch(e){el("status").textContent=String(e.message||e);}
});
el("toggle").addEventListener("click",async()=>{
  try {
    const tab=selected();
    if(!tab) throw Error("Bitte Chat auswählen");
    const result=await send({type:"ACTIVE_TOGGLE",
      tab_id:tab.tab_id,conversation_id:tab.conversation_id});
    await refresh();
    el("status").textContent=result.active
      ? "Chatüberwachung aktiviert | "+(result.sync?.status||"warte auf Snapshot")
      : "Chatüberwachung beendet";
  } catch(e) {el("status").textContent=String(e.message||e);}
});
el("draft-load").addEventListener("click",async()=>{
  clearPreview();
  const tab=selected();
  const version=previewVersion;
  if (!workerOnline || !tab?.enabled) return;
  try {
    const route={tab_id:tab.tab_id,conversation_id:tab.conversation_id};
    const {draft}=await send({type:"ACTIVE_OUTBOUND_PREVIEW",...route});
    if (version!==previewVersion) return;
    if (!draft) {
      el("draft-status").textContent="Für diesen Chat wartet kein Entwurf.";
      return;
    }
    preview={...route,job_id:draft.job_id,document_nonce:draft.document_nonce};
    el("draft-target").textContent=draft.title+" | Tab "+tab.tab_id+" | Chat "+tab.conversation_id+
      " | Ursprungsnachricht "+draft.message_id;
    el("draft-text").value=draft.text;
    el("draft-confirm").disabled=false;
    el("draft-cancel").disabled=false;
    el("draft-preview").hidden=false;
  } catch(error) {
    if (version===previewVersion)
      el("draft-status").textContent=draftErrors[error.message]||"Entwurf konnte nicht geladen werden.";
  }
});
async function resolveDraft(event, cancel) {
  if (!event.isTrusted || !preview || el("draft-confirm").disabled) return;
  const version=previewVersion;
  const text=el("draft-text").value;
  if (!cancel && !text.trim()) {
    el("draft-status").textContent="Bitte einen Nachrichtentext eingeben.";
    return;
  }
  el("draft-confirm").disabled=true;
  el("draft-cancel").disabled=true;
  try {
    const result=await send({
      type:cancel?"ACTIVE_OUTBOUND_CANCEL":"ACTIVE_OUTBOUND_CONFIRM",...preview,text,
    });
    if (version!==previewVersion) return;
    clearPreview();
    el("draft-status").textContent=cancel?"Entwurf verworfen.":result.status==="SENT"?
      "Neuer Beitrag im Ziel-Chat sichtbar.":draftErrors[result.error]||"Versand fehlgeschlagen.";
  } catch(error) {
    if (version!==previewVersion) return;
    if (["possible_secret","generation_active"].includes(error.message)) {
      el("draft-confirm").disabled=false;
      el("draft-cancel").disabled=false;
    } else clearPreview();
    el("draft-status").textContent=draftErrors[error.message]||"Worker oder Ziel-Tab derzeit nicht erreichbar.";
  }
}
el("draft-confirm").addEventListener("click",event=>void resolveDraft(event,false));
el("draft-cancel").addEventListener("click",event=>void resolveDraft(event,true));
void refresh();
