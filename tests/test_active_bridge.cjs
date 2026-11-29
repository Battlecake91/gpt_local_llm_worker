const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const path=require("node:path");
const {createHash,webcrypto}=require("node:crypto");

const source=fs.readFileSync(path.join(__dirname,"../extension-active/bridge.js"),"utf8");

function build({generating=false,conversation="abc-123", withComposer=false, echo=true}={}) {
  let answer="```bash\nzpool status\n```", answerID="turn-2:assistant", now=0, clicks=0;
  const user={
    getAttribute:k=>k==="data-content-search-unit-key"?"turn-1:user":null,
    querySelector:()=>({innerText:"Prüfe mein NAS",textContent:"Prüfe mein NAS"}),
    innerText:"Prüfe mein NAS"
  };
  const assistant={
    getAttribute:k=>k==="data-content-search-unit-key"?answerID:null,
    querySelector:()=>null,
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
  const composer={...stop,tagName:"TEXTAREA",value:"",isConnected:true,
    focus:()=>{document.activeElement=composer;},closest:()=>null,getAttribute:()=>null};
  const sendButton={...stop,getAttribute:()=>null,click:()=>{
    clicks++;
    const text=composer.value;
    composer.value="";
    if(echo) newUsers.push({innerText:text,querySelector:()=>null,
      getAttribute:k=>k==="data-message-id"?"new-user":null});
  }};
  const document={
    documentElement:{},title:"Test: ChatGPT",
    addEventListener:(name, fn)=>{events[name]=fn;},
    querySelector:selector=>selector.includes("#prompt-textarea") && withComposer ? composer : null,
    execCommand:(method,_unused,text)=>{
      if(method==="insertText") composer.value=text;
      if(method==="delete") composer.value="";
      return true;
    },
    querySelectorAll:selector=>{
      if(selector.includes("stop-button"))return generating?[stop]:[];
      if(selector.includes("#prompt-textarea"))return withComposer?[composer]:[];
      if(selector.includes("send-button"))return [sendButton];
      if(selector.includes("data-content-search-unit-key") && selector.includes("assistant"))
        return [user,assistant];
      if(selector.includes("data-content-search-unit-key") && selector.includes("user"))
        return [user,...newUsers];
      return [];
    }
  };
  const chrome={runtime:{id:"fixture-extension",
    onMessage:{addListener:fn=>listeners.push(fn)},
    sendMessage:async msg=>{sent.push(msg);return {ok:true};}
  }};
  const ctx={
    document,location:{href:"https://chatgpt.com/c/"+conversation},chrome,
    BridgeExtractor:{extract:()=>answer},
    MutationObserver:class{observe(){}},
    getComputedStyle:()=>({visibility:"visible"}),
    setTimeout:(fn, delay)=>{if(delay!==450) queueMicrotask(fn);},setInterval:fn=>intervals.push(fn),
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
    setGeneration:(state,text,id)=>{generating=state; if(text)answer=text; if(id)answerID=id;},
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
