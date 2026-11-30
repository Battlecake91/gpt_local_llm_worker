const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const path=require("node:path");
const {createHash,webcrypto}=require("node:crypto");

const source=fs.readFileSync(path.join(__dirname,"../extension-active/bridge.js"),"utf8");

function build({generating=false,conversation="abc-123", withComposer=false, echo=true,
                snapshotReply=()=>({ok:true}), stopLabel="Stoppen", sendVariant="test-id"}={}) {
  let answer="```bash\nzpool status\n```", answerID="turn-2:assistant", now=0, clicks=0;
  let historical, currentUser, actions=false, stopDisabled=false, mutate;
  const timers=[];
  const user={
    getAttribute:k=>k==="data-content-search-unit-key"?"turn-1:user":
      k==="data-message-author-role"?"user":null,
    querySelector:()=>({innerText:"Prüfe mein NAS",textContent:"Prüfe mein NAS"}),
    innerText:"Prüfe mein NAS"
  };
  const assistant={
    getAttribute:k=>k==="data-content-search-unit-key"?answerID:
      k==="data-message-author-role"?"assistant":null,
    querySelector:()=>null,
    querySelectorAll:selector=>actions && selector.includes("copy-turn-action-button")?[stop]:[],
    innerText:"Rendered"
  };
  const stop={
    disabled:false,hidden:false,closest:()=>null,
    getClientRects:()=>[{}]
  };
  const listeners=[];
  const sent=[];
  const intervals=[];
  const events={};
  const newUsers=[];
  const form={querySelectorAll:()=>[]};
  const composer={...stop,tagName:"TEXTAREA",value:"",isConnected:true,
    focus:()=>{document.activeElement=composer;},
    closest:selector=>sendVariant==="test-id" || selector!=="form" ? null : form,getAttribute:()=>null,
    contains:node=>node===composer};
  const sendButton={...stop,id:sendVariant==="test-id" ? "" : "composer-submit-button",
    getAttribute:key=>key==="data-testid" && sendVariant==="test-id" ? "send-button" : null,
    matches:selector=>sendVariant==="localized" && selector.includes('aria-label="Prompt senden"'),
    click:()=>{
    clicks++;
    const text=composer.value;
    composer.value="";
    if(echo) newUsers.push({innerText:text,querySelector:()=>null,
      getAttribute:k=>k==="data-message-id"?"new-user":null});
  }};
  const document={
    documentElement:{},title:"Test: ChatGPT",readyState:"complete",
    addEventListener:(name, fn)=>{events[name]=fn;},
    querySelector:selector=>selector.includes("#prompt-textarea") && withComposer ? composer : null,
    execCommand:(method,_unused,text)=>{
      if(method==="insertText") composer.value=text;
      if(method==="delete") composer.value="";
      return true;
    },
    querySelectorAll:selector=>{
      if(selector.includes("stop-button"))return generating && selector.includes(stopLabel)?
        [{...stop,disabled:stopDisabled}]:[];
      if(selector.includes("#prompt-textarea"))return withComposer?[composer]:[];
      if(selector.includes("send-button"))return sendVariant==="missing" ? [] : [sendButton];
      if(selector.includes("data-content-search-unit-key") && selector.includes("assistant"))
        return currentUser ? [user,historical,currentUser,assistant] : [user,assistant];
      if(selector.includes("data-content-search-unit-key") && selector.includes("user"))
        return [user,...newUsers];
      return [];
    }
  };
  const chrome={runtime:{id:"fixture-extension",
    onMessage:{addListener:fn=>listeners.push(fn)},
    sendMessage:async msg=>{sent.push(msg);return snapshotReply();}
  }};
  const ctx={
    document,location:{href:"https://chatgpt.com/c/"+conversation},chrome,
    BridgeExtractor:{extract:node=>node===historical?historical.text:answer},
    MutationObserver:class{constructor(callback){mutate=callback;}observe(){}},
    getComputedStyle:()=>({visibility:"visible"}),
    setTimeout:(fn, delay)=>{if(delay===50 || delay===100) queueMicrotask(fn); else timers.push({fn,delay});},
    setInterval:fn=>intervals.push(fn),
    Date:{now:()=>now},crypto:{randomUUID:()=>"1".repeat(36),subtle:webcrypto.subtle},TextEncoder,
    window:{addEventListener(){}},URL
  };
  ctx.globalThis=ctx;
  vm.runInNewContext(source,ctx);
  function getSnapshot(observe){
    let value;
    listeners[0]({type:"ACTIVE_REQUEST_SNAPSHOT",observe,conversation_id:conversation},{},
      response=>value=response.snapshot);
    return value;
  }
  const send=job=>new Promise(resolve=>listeners[0](
    {type:"ACTIVE_SEND_DRAFT",job}, {id:chrome.runtime.id}, resolve));
  return {getSnapshot,sent,intervals,ctx,send,composer,
    setGeneration:(state,text,id)=>{generating=state; if(text!==undefined)answer=text; if(id!==undefined)answerID=id;},
    setActions:enabled=>{actions=enabled;},
    setStopDisabled:disabled=>{stopDisabled=disabled;},
    newPrompt:()=>{
      const previousID=answerID;
      historical={...assistant,text:answer,getAttribute:key=>key==="data-message-id"?previousID:
        key==="data-message-author-role"?"assistant":null};
      currentUser={...user,getAttribute:key=>key==="data-message-id"?"turn-3:user":user.getAttribute(key),
        querySelector:()=>({innerText:"Nächste Frage"})};
    },
    submit:()=>{
      composer.value="Nächste Frage";
      events.click({isTrusted:true,target:{closest:selector=>selector.includes("send-button")?sendButton:null}});
      composer.value="";
    },
    typePrompt:()=>{
      composer.value="Nächste\n  Frage";
      events.input({isTrusted:true,target:composer});
    },
    mutate:()=>mutate(),
    timed:()=>{const next=timers.shift();if(next){now+=next.delay; next.fn();}},
    advance:()=>{now+=700;}, clicks:()=>clicks,
    cancel:()=>events.click({isTrusted:true,target:{closest:()=>stop}})};
}

test("opt-in bridge snapshot includes nearest visible user and assistant messages",()=>{
  const h=build();
  let current=h.getSnapshot();
  assert.equal(current.conversation_id,"abc-123");
  assert.equal(current.messages.length,2);
  assert.equal(current.messages[0].role,"user");
  assert.equal(current.messages[0].text,"Prüfe mein NAS");
  assert.equal(current.messages[1].role,"assistant");
  assert.equal(current.messages[1].text,"```bash\nzpool status\n```");
  assert.equal(current.messages[1].complete,false);
  h.getSnapshot();current=h.getSnapshot();
  assert.equal(current.messages[1].complete,true);
});

test("a visible stop control prevents completed status",()=>{
  const h=build({generating:true});
  for(let i=0;i<5;i++){
    const result=h.getSnapshot();
    assert.equal(result.generating,true);
    assert.equal(result.messages[1].complete,false);
  }
});

test("background tab can answer explicit snapshot request without sending a chat message",()=>{
  const h=build();
  assert.equal(h.intervals.length,1);
  const snap=h.getSnapshot();
  assert.equal(snap.messages.length,2);
  assert.equal(h.sent.length,0);
});

test("only an opted-in loaded document advertises snapshot tracking",()=>{
  const h=build();
  assert.equal(h.getSnapshot().capture_state,undefined);
  h.getSnapshot(true);
  assert.equal(h.getSnapshot().capture_state,"tracking");
  h.ctx.document.readyState="interactive";
  assert.equal(h.getSnapshot().capture_state,undefined);
});

test("unsupported or unbound URLs return no snapshot",()=>{
  const h=build();
  h.ctx.location.href="https://chatgpt.com/";
  assert.equal(h.getSnapshot(),null);
});

test("only an observed, stabilized generation is offered for automatic analysis",()=>{
  const h=build();
  h.getSnapshot(true);
  for(let i=0;i<4;i++) assert.equal(h.getSnapshot().completed_message_id,undefined);
  h.setGeneration(true,"Bit","turn-4:assistant");
  h.getSnapshot();
  h.setGeneration(false,"Bitte prüfen");
  assert.equal(h.getSnapshot().completed_message_id,undefined);
  h.advance();
  h.getSnapshot();
  assert.equal(h.getSnapshot().completed_message_id,"turn-4:assistant");
  const reload=build();
  reload.getSnapshot(true);
  reload.advance();
  reload.getSnapshot();
  assert.equal(reload.getSnapshot().completed_message_id,undefined);
});

test("a short localized Stop transition survives debounce and a replaced final DOM ID",()=>{
  const h=build({stopLabel:"Antwortgenerierung stoppen"});
  h.getSnapshot(true);
  h.setGeneration(true,"Teil","temporäre-id");
  h.mutate(); // Streaming begins and ends before the next snapshot.
  h.setGeneration(false,"Vollständig","finale-id");
  h.mutate();
  assert.equal(h.getSnapshot().completed_message_id,undefined);
  h.advance();
  assert.equal(h.getSnapshot().completed_message_id,"finale-id");
});

test("a disabled Stop control cannot block finalization and a same-chat fragment preserves the observation",()=>{
  const h=build();
  h.getSnapshot(true);
  h.setGeneration(true,"Teilantwort","streaming-id");
  h.getSnapshot();
  h.ctx.location.href+="?model=auto#fragment";
  h.setGeneration(true,"Fertige Antwort","persistierte-id");
  h.setStopDisabled(true);
  assert.equal(h.getSnapshot().generating,false);
  h.advance();
  assert.equal(h.getSnapshot().completed_message_id,"persistierte-id");
});

test("a new paired turn with reply actions can recover a missed Stop, but history and quiet text cannot",()=>{
  const h=build({withComposer:true});
  h.setActions(true);
  h.getSnapshot(true);
  h.advance();
  h.getSnapshot();
  assert.equal(h.getSnapshot().completed_message_id,undefined);
  h.submit();
  h.newPrompt();
  h.setActions(false);
  h.setGeneration(false,"Antwort","turn-4:assistant");
  h.getSnapshot();
  h.advance();
  h.getSnapshot();
  assert.equal(h.getSnapshot().completed_message_id,undefined);
  h.setActions(true);
  assert.equal(h.getSnapshot().completed_message_id,undefined);
  h.advance();
  assert.equal(h.getSnapshot().completed_message_id,"turn-4:assistant");
});

test("history loaded after the first snapshot remains idle without an observed composer submission",()=>{
  const h=build();
  h.getSnapshot(true);
  h.newPrompt();
  h.setGeneration(false,"","turn-4:assistant");
  h.getSnapshot();
  h.setActions(true);
  h.setGeneration(false,"Weiterer geladener Verlauf","turn-4:assistant");
  h.getSnapshot();
  h.advance();
  h.getSnapshot();
  assert.equal(h.getSnapshot().completed_message_id,undefined);
  assert.equal(h.getSnapshot().observed_prompt_id,undefined);
});

test("a consumed typed draft verifies a stable reply without Stop, reply actions or a recognized Send button",()=>{
  const h=build({withComposer:true});
  h.getSnapshot(true);
  h.typePrompt();
  h.newPrompt();
  h.setGeneration(false,"","turn-4:assistant");
  assert.equal(h.getSnapshot().messages.at(-1).role,"user");
  h.composer.value="";
  h.setGeneration(false,"Fertige Antwort","turn-4:assistant");
  assert.equal(h.getSnapshot().observed_prompt_id,undefined);
  h.getSnapshot();
  const reply=h.getSnapshot();
  assert.equal(reply.messages.at(-1).complete,true);
  assert.equal(reply.completed_message_id,undefined);
  assert.equal(reply.observed_prompt_id,"turn-3:user");
});

test("an observed composer submission verifies an identical answer in a new turn without a single-user snapshot",()=>{
  const h=build({withComposer:true});
  const old=h.getSnapshot(true).messages.at(-1);
  h.submit();
  h.newPrompt();
  h.setGeneration(false,old.text,"turn-4:assistant");
  h.getSnapshot();
  h.getSnapshot();
  const reply=h.getSnapshot();
  assert.equal(reply.messages.at(-1).text,old.text);
  assert.equal(reply.observed_prompt_id,"turn-3:user");
});

test("reply actions appearing after cancellation cannot turn a partial answer into a completion",()=>{
  const h=build({withComposer:true});
  h.getSnapshot(true);
  h.submit();
  h.newPrompt();
  h.setGeneration(true,"","turn-4:assistant");
  h.getSnapshot();
  h.cancel();
  h.setGeneration(false);
  h.getSnapshot();
  h.advance();
  h.getSnapshot();
  h.setActions(true);
  h.setGeneration(false,"Teilantwort nach Stop");
  h.getSnapshot();
  h.advance();
  assert.equal(h.getSnapshot().completed_message_id,undefined);
  assert.equal(h.getSnapshot().observed_prompt_id,undefined);
});

test("a busy transfer retains the marker for retry until the worker accepts it",async()=>{
  const pending=[{ok:true,status:"busy"},{ok:true}];
  const h=build({snapshotReply:()=>pending.shift()});
  h.getSnapshot(true);
  h.setGeneration(true,"Teilantwort","turn-4:assistant");
  h.getSnapshot();
  h.setGeneration(false,"Fertig");
  h.getSnapshot();
  h.advance();
  h.timed();
  await new Promise(setImmediate);
  assert.equal(h.sent[0].snapshot.completed_message_id,"turn-4:assistant");
  h.timed();
  await new Promise(setImmediate);
  assert.equal(h.sent[1].snapshot.completed_message_id,"turn-4:assistant");
  assert.equal(h.getSnapshot().completed_message_id,undefined);
});

test("reload acknowledgment enables observation without making the initial snapshot a new answer",async()=>{
  const h=build({snapshotReply:()=>({ok:true,observe:true})});
  h.timed();
  await new Promise(setImmediate);
  h.setGeneration(true,"Teilantwort","turn-4:assistant");
  h.mutate();
  h.setGeneration(false,"Fertige Antwort");
  h.getSnapshot();
  h.advance();
  assert.equal(h.getSnapshot().completed_message_id,"turn-4:assistant");
  assert.equal(h.sent[0].snapshot.completed_message_id,undefined);
});

test("a trusted Stop click cancels the pending completion and route changes reset it",()=>{
  const h=build();
  h.getSnapshot(true);
  h.setGeneration(true,"Teilantwort","turn-4:assistant");
  h.getSnapshot();
  h.cancel();
  h.setGeneration(false);
  h.getSnapshot();
  h.advance();
  h.getSnapshot();
  const cancelled=h.getSnapshot();
  assert.equal(cancelled.completed_message_id,undefined);
  assert.equal(cancelled.messages.at(-1).complete,false);
  assert.equal(cancelled.capture_state,"cancelled");
  h.ctx.location.href="https://chatgpt.com/c/other-123";
  assert.equal(h.getSnapshot().completed_message_id,undefined);
});

const job={job_id:"draft-1",conversation_id:"abc-123",
  document_nonce:"1".repeat(36),text:"Manueller Probeentwurf",message_id:"turn-1:user",
  answer_sha256:createHash("sha256").update("Prüfe mein NAS").digest("hex")};

test("explicit draft inserts the reviewed text and requires a new matching user turn",async()=>{
  const h=build({withComposer:true});
  h.getSnapshot(true);
  assert.equal(h.clicks(),0);
  const receipt=await h.send(job);
  assert.equal(receipt.status,"SENT");
  assert.equal(receipt.observed_message_id,"new-user");
  assert.equal((await h.send(job)).status,"FAILED");
  assert.equal(h.clicks(),1);
});

test("preauthorized reply can only follow the latest complete assistant turn",async()=>{
  const h=build({withComposer:true});
  const origin=h.getSnapshot(true).messages.at(-1);
  const automatic={...job,text:"Weiter",latest_only:true,message_id:origin.message_id,
    answer_sha256:createHash("sha256").update(origin.text).digest("hex")};
  h.newPrompt();
  h.setGeneration(false,"Spätere Antwort","turn-4:assistant");
  assert.equal((await h.send(automatic)).error,"origin_message_changed");
  assert.equal(h.clicks(),0);
  const latest=h.getSnapshot().messages.at(-1);
  const receipt=await h.send({...automatic,message_id:latest.message_id,
    answer_sha256:createHash("sha256").update(latest.text).digest("hex")});
  assert.equal(receipt.status,"SENT");
  assert.equal(h.clicks(),1);
});

test("a localized composer send control outside the form receives the reply exactly once",async()=>{
  const h=build({withComposer:true,sendVariant:"localized"});
  h.getSnapshot(true);
  h.advance();
  const origin=h.getSnapshot().messages.at(-1);
  const reply={...job,text:"rot",latest_only:true,message_id:origin.message_id,
    answer_sha256:createHash("sha256").update(origin.text).digest("hex")};
  const receipt=await h.send(reply);
  assert.equal(receipt.status,"SENT",receipt.error);
  assert.equal(h.clicks(),1);
  const absent=build({withComposer:true,sendVariant:"missing"});
  absent.getSnapshot(true);
  assert.equal((await absent.send(job)).error,"send_unavailable");
  assert.equal(absent.clicks(),0);
  assert.equal(absent.composer.value,"");
});

test("wrong chat, reload, generation, absent composer and unconfirmed click are not successful",async()=>{
  const h=build({withComposer:true});
  h.getSnapshot(true);
  assert.equal((await h.send({...job,conversation_id:"changed"})).error,"tab_closed_or_changed");
  assert.equal((await h.send({...job,document_nonce:"2".repeat(36)})).error,"document_changed");
  assert.equal((await h.send({...job,answer_sha256:"0".repeat(64)})).error,"origin_message_changed");
  h.setGeneration(true);
  assert.equal((await h.send(job)).error,"generation_active");
  assert.equal(h.clicks(),0);
  const missing=build();
  missing.getSnapshot(true);
  assert.equal((await missing.send(job)).error,"composer_unavailable");
  const noEcho=build({withComposer:true,echo:false});
  noEcho.getSnapshot(true);
  assert.equal((await noEcho.send(job)).error,"confirmation_missing");
  assert.equal(noEcho.clicks(),1);
});
