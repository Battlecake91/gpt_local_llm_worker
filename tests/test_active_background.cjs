const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const path=require("node:path");
const source=fs.readFileSync(path.join(__dirname,"../extension-active/background.js"),"utf8");

function setup({serverExtensionId="a".repeat(32),snapshotResponse=null,missingReceiver=false,
                outboundResponse, apiResponse, persisted, session={}}={}) {
  const listeners={},store={local:persisted || {bridgeToken:"x".repeat(64)},session};
  const tabs=[
    {id:11,windowId:1,active:true,title:"Andere Seite",url:"https://example.org/"},
    {id:22,windowId:2,active:false,title:"ZFS Diagnose",url:"https://chatgpt.com/c/chat-222"},
    {id:33,windowId:3,active:false,title:"GitHub Workflow",url:"https://chatgpt.com/c/chat-333"},
    {id:44,windowId:4,active:true,title:"Nicht unterstützte ChatGPT-Startseite",url:"https://chatgpt.com/"}
  ];
  const chrome={
    runtime:{
      id:"a".repeat(32),
      getURL:p=>"chrome-extension://"+"a".repeat(32)+"/"+p,
      onMessage:{addListener:f=>listeners.message=f},
      onStartup:{addListener:f=>listeners.startup=f}
    },
    storage:{
      local:{
        setAccessLevel:async()=>{},
        get:async k=>({[k]:store.local[k]}),
        set:async obj=>Object.assign(store.local,obj)
      },
      session:{
        setAccessLevel:async()=>{},
        get:async k=>({[k]:store.session[k]}),
        set:async obj=>Object.assign(store.session,obj)
      }
    },
    tabs:{
      query:async()=>tabs,
      get:async id=>tabs.find(t=>t.id===id)||null,
      sendMessage:async(id,message)=>{
        messages.push({id,message});
        if(message.type==="ACTIVE_SEND_DRAFT") return outboundResponse?.();
        if(missingReceiver && injections.length===0)throw Error("Receiving end does not exist");
        return snapshotResponse;
      },
      onRemoved:{addListener:f=>listeners.removed=f},
      onUpdated:{addListener:f=>listeners.updated=f}
    },
    alarms:{
      create:()=>{},
      onAlarm:{addListener:f=>listeners.alarm=f}
    },
    scripting:{
      executeScript:async options=>{injections.push(options);return [];}
    }
  };
  const requests=[];
  const injections=[];
  const messages=[];
  const fetch=async(uri,options)=>{
    requests.push({uri,options});
    return apiResponse?.(uri,options) ||
      {ok:true,json:async()=>({ok:true,extension_id:serverExtensionId})};
  };
  vm.runInNewContext(source,{chrome,fetch,URL,AbortSignal,
    setTimeout,console});
  const invoke=(msg,sender={url:chrome.runtime.getURL("popup.html")})=>
    new Promise(resolve=>listeners.message(msg,sender,result=>resolve(result)));
  return {tabs,store,requests,injections,invoke,listeners,chrome,messages};
}

test("popup enumerates open chats across all windows without active-tab assumptions",async()=>{
  const h=setup();
  const result=await h.invoke({type:"ACTIVE_GET"});
  assert.equal(result.ok,true);
  assert.equal(result.connected,true);
  assert.deepEqual(Array.from(result.tabs,t=>t.tab_id),[22,33]);
  assert.equal(result.tabs[0].title,"ZFS Diagnose");
});
test("explicit tab selection can enable and deactivate nonfocused chat",async()=>{
  const h=setup();
  let result=await h.invoke({type:"ACTIVE_TOGGLE",tab_id:33,conversation_id:"chat-333"});
  assert.equal(result.active,true);
  assert.equal(h.store.local.activeTabs[33],"chat-333");
  const listing=await h.invoke({type:"ACTIVE_GET"});
  assert.equal(listing.tabs[1].enabled,true);
  result=await h.invoke({type:"ACTIVE_TOGGLE",tab_id:33,conversation_id:"chat-333"});
  assert.equal(result.active,false);
  assert.equal(h.store.local.activeTabs[33],undefined);
});
test("cannot activate changed chat, arbitrary webpage or other tab's conversation",async()=>{
  const h=setup();
  for(const [tab_id,conversation_id] of [[33,"chat-222"],[11,"chat-222"],[999,"chat-333"]]){
    const result=await h.invoke({type:"ACTIVE_TOGGLE",tab_id,conversation_id});
    assert.equal(result.ok,false);
    assert.equal(result.error.includes("tab_closed_or_changed"),true);
  }
  assert.equal(Object.keys(h.store.local.activeTabs||{}).length,0);
});
test("content scripts cannot enumerate browser tabs or toggle monitoring",async()=>{
  const h=setup();
  for(const type of ["ACTIVE_GET","ACTIVE_TOGGLE","ACTIVE_ENABLE"]){
    const result=await h.invoke({type},{tab:{id:33,url:"https://chatgpt.com/c/chat-333"}});
    assert.equal(result.ok,false);
    assert.equal(result.error,"popup_only");
  }
});

test("current-tab activation is idempotent and survives an extension reload", async()=>{
  const first=setup();
  first.tabs[1].active=true;
  const request={type:"ACTIVE_ENABLE",tab_id:22,conversation_id:"chat-222"};
  assert.equal((await first.invoke(request)).active,true);
  assert.equal((await first.invoke(request)).active,true);
  const reloaded=setup({persisted:first.store.local});
  const listing=await reloaded.invoke({type:"ACTIVE_GET"});
  assert.equal(listing.tabs[0].enabled,true);
  assert.equal((await reloaded.invoke({...request,tab_id:33,conversation_id:"chat-333"})).error,"tab_not_active");
  reloaded.tabs[1].url="https://chatgpt.com/c/another-chat";
  assert.equal((await reloaded.invoke({type:"ACTIVE_GET"})).tabs[0].enabled,false);
});

test("an available legacy session is migrated once", async()=>{
  const first=setup({session:{activeTabs:{22:"chat-222"}}});
  assert.equal((await first.invoke({type:"ACTIVE_GET"})).tabs[0].enabled,true);
  await first.invoke({type:"ACTIVE_TOGGLE",tab_id:22,conversation_id:"chat-222"});
  const reloaded=setup({persisted:first.store.local,session:first.store.session});
  assert.equal((await reloaded.invoke({type:"ACTIVE_GET"})).tabs[0].enabled,false);
});

test("health pairing rejects worker configured for another extension", async()=>{
  const h=setup({serverExtensionId:"b".repeat(32)});
  const result=await h.invoke({type:"ACTIVE_GET"});
  assert.equal(result.ok,true);
  assert.equal(result.connected,false);
  assert.equal(result.connectionError,"worker_extension_id_mismatch");
  const rejected=await h.invoke({
    type:"ACTIVE_TOGGLE",tab_id:22,conversation_id:"chat-222"
  });
  assert.equal(rejected.ok,false);
  assert.equal(rejected.error,"worker_extension_id_mismatch");
});


test("activation diagnoses missing content receiver instead of reporting synced",async()=>{
  const h=setup();
  const result=await h.invoke({type:"ACTIVE_TOGGLE",tab_id:22,conversation_id:"chat-222"});
  assert.equal(result.ok,true);
  assert.equal(result.active,true);
  assert.equal(result.sync.status,"no_snapshot");
  const list=await h.invoke({type:"ACTIVE_GET"});
  assert.equal(list.tabs[0].sync.status,"no_snapshot");
  assert.equal(list.tabs[0].enabled,true);
});

test("explicit resync reports accepted snapshot and keeps tab binding",async()=>{
  const h=setup({snapshotResponse:{snapshot:{
    conversation_id:"chat-222",title:"ZFS Diagnose",generating:false,
    messages:[{role:"user",message_id:"one",text:"Status NAS",complete:true}]
  }}});
  const start=await h.invoke({type:"ACTIVE_TOGGLE",tab_id:22,conversation_id:"chat-222"});
  assert.equal(start.ok,true);
  assert.equal(start.sync.status,"synced");
  assert.equal(start.sync.messageCount,1);
  const resync=await h.invoke({type:"ACTIVE_SYNC_NOW",tab_id:22,conversation_id:"chat-222"});
  assert.equal(resync.ok,true);
  assert.equal(resync.sync.status,"synced");
  assert.ok(h.requests.some(x=>x.uri.endsWith("/v2/snapshot")));
});

test("sync cannot be requested for an unmonitored tab",async()=>{
  const h=setup();
  const r=await h.invoke({type:"ACTIVE_SYNC_NOW",tab_id:33,conversation_id:"chat-333"});
  assert.equal(r.ok,false);
  assert.equal(r.error,"chat_not_enabled");
});

test("existing ChatGPT tab without content receiver is bootstrapped only after explicit activation",async()=>{
  const h=setup({missingReceiver:true,snapshotResponse:{snapshot:{
    conversation_id:"chat-222",title:"ZFS Diagnose",generating:false,
    messages:[{role:"user",message_id:"u",text:"NAS",complete:true}]
  }}});
  const result=await h.invoke({type:"ACTIVE_TOGGLE",tab_id:22,conversation_id:"chat-222"});
  assert.equal(result.ok,true);
  assert.equal(result.sync.status,"synced");
  assert.equal(h.injections.length,1);
  assert.equal(h.injections[0].target.tabId,22);
  assert.deepEqual(Array.from(h.injections[0].files),["extractor.js","bridge.js"]);
});
test("nonactive chat can never trigger content script injection",async()=>{
  const h=setup({missingReceiver:true});
  const result=await h.invoke({type:"ACTIVE_SYNC_NOW",tab_id:33,conversation_id:"chat-333"});
  assert.equal(result.ok,false);
  assert.equal(h.injections.length,0);
});

test("a reloaded top-frame sync resumes observation only for an opted-in conversation",async()=>{
  const h=setup();
  h.store.session.activeTabs={22:"chat-222"};
  const snapshot={conversation_id:"chat-222",messages:[],capture_state:"tracking"};
  const tab=h.tabs[1];
  const untrusted=await h.invoke({type:"ACTIVE_CHAT_SNAPSHOT",snapshot},{tab,frameId:3});
  assert.equal(untrusted.observe,undefined);
  const trusted=await h.invoke({type:"ACTIVE_CHAT_SNAPSHOT",snapshot},{tab,frameId:0});
  assert.equal(trusted.observe,true);
  const status=await h.invoke({type:"ACTIVE_GET"});
  assert.equal(status.tabs.find(tab=>tab.tab_id===22).sync.captureState,"tracking");
  const disabled=await h.invoke({type:"ACTIVE_CHAT_SNAPSHOT",
    snapshot:{...snapshot,conversation_id:"chat-333"}},{tab:h.tabs[2],frameId:0});
  assert.equal(disabled.observe,undefined);
});

const nonce="1".repeat(36);
const draft={job_id:"2".repeat(32),document_nonce:nonce,text:"Manueller Entwurf"};
const route={tab_id:22,conversation_id:"chat-222"};

function outboundFixture(outboundResponse, onClaim) {
  let claimed=false;
  const h=setup({
    snapshotResponse:{snapshot:{conversation_id:"chat-222",document_nonce:nonce,
      generating:false,messages:[]}},
    outboundResponse,
    apiResponse:uri=>{
      if(uri.endsWith("/claim")) {
        if(claimed) return {ok:false,status:409,json:async()=>({detail:"draft_not_current"})};
        claimed=true;
        onClaim?.(h);
        return {ok:true,json:async()=>({claim_id:"3".repeat(32),text:draft.text})};
      }
      if(uri.endsWith("/22/chat-222")) return {ok:true,json:async()=>({draft})};
    },
  });
  h.store.session.activeTabs={22:"chat-222",33:"chat-333"};
  return h;
}

test("preview alone and a page message cannot claim or dispatch a draft",async()=>{
  const h=outboundFixture();
  const preview=await h.invoke({type:"ACTIVE_OUTBOUND_PREVIEW",...route});
  assert.equal(preview.draft.job_id,draft.job_id);
  const confirm=await h.invoke({type:"ACTIVE_OUTBOUND_CONFIRM",...route,...draft},
    {url:"https://chatgpt.com/c/chat-222",tab:{id:22}});
  assert.equal(confirm.error,"popup_only");
  assert.equal(h.requests.some(r=>r.uri.endsWith("/claim")),false);
  assert.equal(h.messages.length,0);
});

test("confirmed draft is dispatched once to the originating tab and records its receipt",async()=>{
  const h=outboundFixture(()=>({status:"SENT",observed_message_id:"new-u1"}));
  const confirm={type:"ACTIVE_OUTBOUND_CONFIRM",...route,...draft};
  assert.equal((await h.invoke(confirm)).status,"SENT");
  assert.equal((await h.invoke(confirm)).error,"draft_not_current");
  const sends=h.messages.filter(item=>item.message.type==="ACTIVE_SEND_DRAFT");
  assert.equal(sends.length,1);
  assert.equal(sends[0].id,22);
  assert.equal(JSON.parse(h.requests.find(r=>r.uri.endsWith("/receipt")).options.body).observed_message_id,"new-u1");
});

test("sync dispatches only a server-authorized fixed reply for the enabled document",async()=>{
  const snapshot={...route,document_nonce:nonce,generating:false,
    messages:[{role:"assistant",complete:true}]};
  let reply={...draft,text:"arbitrary text"};
  let claimed=false;
  const h=setup({
    snapshotResponse:{snapshot},
    outboundResponse:()=>({status:"SENT",observed_message_id:"new-u2"}),
    apiResponse:(uri,options)=>{
      if(uri.endsWith("/ready")) return {ok:true,json:async()=>({reply:claimed?null:reply})};
      if(uri.endsWith("/claim")) {
        const body=JSON.parse(options.body);
        assert.equal(body.approved_reply,true);
        assert.equal(body.text,"rot");
        claimed=true;
        return {ok:true,json:async()=>({claim_id:"3".repeat(32),text:"rot",latest_only:true})};
      }
    }
  });
  const sync={...route,type:"ACTIVE_SYNC_NOW"};
  h.store.session.activeTabs={22:"chat-222"};
  await h.invoke(sync);
  reply={...draft,text:"rot",document_nonce:"9".repeat(36)};
  await h.invoke(sync);
  assert.equal(h.requests.some(r=>r.uri.endsWith("/claim")),false);
  reply={...draft,text:"rot",document_nonce:nonce};
  await h.invoke(sync);
  await h.invoke(sync);
  const sends=h.messages.filter(item=>item.message.type==="ACTIVE_SEND_DRAFT");
  assert.equal(sends.length,1);
  assert.equal(sends[0].id,22);
  assert.equal(sends[0].message.job.latest_only,true);
  assert.equal(JSON.parse(h.requests.find(r=>r.uri.endsWith("/receipt")).options.body).observed_message_id,"new-u2");
});

test("navigation after claim and a broken content channel write failed receipts",async()=>{
  for (const [outbound, onClaim, expected] of [
    [()=>({status:"SENT"}), h=>{h.tabs[1].url="https://chatgpt.com/c/chat-333";}, "tab_closed_or_changed"],
    [()=>{throw Error("disconnected");}, undefined, "delivery_uncertain"],
  ]) {
    const h=outboundFixture(outbound,onClaim);
    const result=await h.invoke({type:"ACTIVE_OUTBOUND_CONFIRM",...route,...draft});
    assert.equal(result.status,"FAILED");
    assert.equal(result.error,expected);
    if(onClaim)assert.equal(h.messages.some(m=>m.message.type==="ACTIVE_SEND_DRAFT"),false);
    assert.equal(JSON.parse(h.requests.find(r=>r.uri.endsWith("/receipt")).options.body).status,"FAILED");
  }
});
