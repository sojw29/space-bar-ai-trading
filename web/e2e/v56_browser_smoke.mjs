/* V56: real Chromium + software WebGL browser smoke against LOCAL Python API.
 * No Binance network access, private API keys or trading actions.
 */
import assert from "node:assert/strict";
import {spawn,spawnSync} from "node:child_process";
import {mkdtemp, writeFile, readFile, mkdir, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import path from "node:path";
import {fileURLToPath} from "node:url";
import {chromium} from "playwright";
import {build} from "esbuild";

const here=path.dirname(fileURLToPath(import.meta.url));
const repo=path.resolve(here,"../..");
const output=process.env.SPACEBAR_BROWSER_ARTIFACTS?
 path.resolve(repo,process.env.SPACEBAR_BROWSER_ARTIFACTS):
 path.join(repo,"reports/v56/browser-artifacts");
const port=Number(process.env.SPACEBAR_TEST_PORT||18956);
const base="http://127.0.0.1:"+port;
const moduleURL="https://cdn.jsdelivr.net/npm/three@0.180.0/build/three.module.js";
const runDir=await mkdtemp(path.join(tmpdir(),"spacebar-v56-"));
let server=null,browser=null;
let apiStderr="";
const errors=[];
async function waitForApi(){
 const deadline=Date.now()+12000;
 while(Date.now()<deadline){
  if(server.exitCode!==null)throw Error("local Python server exited: "+server.exitCode);
  try{
   const r=await fetch(base+"/health",{signal:AbortSignal.timeout(900)});
   if(r.ok)return;
  }catch(_){}
  await new Promise(r=>setTimeout(r,200));
 }
 throw Error("localhost Python API did not start");
}
async function smoke(){
 await mkdir(output,{recursive:true});
 const last=Math.floor((Date.now()/1000-900)/300)*300;
 const start=last-79*300;
 let csv="timestamp,open,high,low,close,volume\n";
 for(let i=0;i<80;i++){
  const price=50000+i*4;
  csv+=[start+i*300,price-1,price+8,price-8,price,100+i].join(",")+"\n";
 }
 const csvPath=path.join(runDir,"BTC_5m.csv");
 await writeFile(csvPath,csv,"utf8");
 const sessionDir=path.join(runDir,"meeting session");
 const workflowStatusPath=path.join(sessionDir,"workflow_status.json");
 const selectedTranscriptPath=path.join(sessionDir,"latest.json");
 const briefPath=path.join(runDir,"commander brief.json");
 const brief={version:"V229.0",report_type:"DETERMINISTIC_COMMANDER_RESEARCH_BRIEF",
  research_only:true,orders_enabled:false,realtime:false,ai_agents_running:false,
  trade_signals_available:false,backtest_verified:false,commander:{status:"COMPILED_NOT_AI"},
  source_generated_at_utc:new Date(Date.now()-10*60000).toISOString(),
  generated_at_utc:new Date(Date.now()-5*60000).toISOString(),market_source:"BYBIT_USDT_PERPETUAL_5M",
  markets:["BTCUSDT","ETHUSDT","SOLUSDT"].map(symbol=>({symbol,trend_observation:"SMA50_ABOVE_SMA200",
   volume_ratio_20:1.2,risk_status:"NO_TRADE_AUTHORIZATION",research_conclusion:"DESCRIPTIVE_ONLY"}))};
 await writeFile(briefPath,JSON.stringify(brief),"utf8");
 // This is the actual check-only CLI. A dummy key replaces inherited credentials.
 const preparation=spawnSync(process.env.PYTHON||"python3",
  ["agents/ai_meeting_workflow.py",briefPath,"--meeting-session",sessionDir,"--model","fixture-model","--json"],
  {cwd:repo,encoding:"utf8",timeout:15000,env:{...process.env,OPENAI_API_KEY:"browser-fixture-key-not-real"}});
 assert.equal(preparation.status,0,preparation.stderr);
 assert.ok(!(preparation.stdout+preparation.stderr).includes("browser-fixture-key-not-real"));
 const prepared=JSON.parse(preparation.stdout),executionId=prepared.execution_id;
 assert.equal(prepared.status,"READY_NO_MODEL_CALLS");assert.equal(prepared.model_calls_performed,0);
 assert.equal(prepared.provider_verified,false);assert.equal(prepared.orders_enabled,false);
 const workflowStatus=JSON.parse(await readFile(workflowStatusPath,"utf8"));
 assert.equal(workflowStatus.execution_id,executionId);assert.equal(workflowStatus.workflow_stage,"SETUP");
 await assert.rejects(readFile(selectedTranscriptPath),{code:"ENOENT"});
 server=spawn(process.env.PYTHON||"python3",
  ["-u","agents/dashboard_api_v28.py","--port",String(port),"--history",csvPath,"--meeting-session",sessionDir],
  {cwd:repo,env:{...process.env,PYTHONPATH:[repo,process.env.PYTHONPATH].filter(Boolean).join(path.delimiter)},stdio:["ignore","pipe","pipe"]});
 server.stderr.on("data",data=>{apiStderr=(apiStderr+String(data)).slice(-8192);});
 await waitForApi();
 const market=await (await fetch(base+"/api/v1/market")).json();
 assert.equal(market.paper_only,true);
 assert.equal(market.orders_enabled,false);
 assert.equal(market.realtime,false);
 assert.equal(market.candles.length,60);
 const bundling=await build({
  entryPoints:[path.join(here,"node_modules/three/build/three.module.js")],
  format:"esm",bundle:true,platform:"browser",write:false,
  logLevel:"silent",target:"es2022"
 });
 const bundledThree=bundling.outputFiles[0].text;
 browser=await chromium.launch({
  headless:true,
  executablePath:process.env.CHROMIUM_PATH||undefined,
  args:["--enable-webgl","--use-gl=angle","--use-angle=swiftshader",
        "--disable-gpu-sandbox","--no-sandbox"]
 });
 const context=await browser.newContext({viewport:{width:1360,height:900},deviceScaleFactor:1.5});
 // Capture all page crashes, including short-lived pages not covered by local handlers.
 context.on("page",p=>{
  p.on("crash",()=>errors.push("Chromium page crashed: "+p.url()));
 });
 async function serveThree(page){
  await page.route(moduleURL,route=>route.fulfill({
   status:200,contentType:"text/javascript; charset=utf-8",body:bundledThree
  }));
 }
 const page=await context.newPage();
 page.on("pageerror",e=>errors.push(String(e)));
 // Count actual WebGL clears independently of the office performance display.
 await page.addInitScript(()=>{
  const gl=WebGL2RenderingContext.prototype,clear=gl.clear;
  window.stageClears=0;
  gl.clear=function(...args){
   if(this.canvas.closest?.("#stage"))window.stageClears++;
   return clear.apply(this,args);
  };
 });
 await serveThree(page);
 await page.goto(base+"/office3d",{waitUntil:"domcontentloaded"});
 await page.locator('#stage[data-render-ready="true"]').waitFor({timeout:35000});
 // Use the real configured status file and actual API, with no route fixture.
 const progressStatus=page.locator("#meeting-progress-status");
 await page.locator('#meeting-progress-status[data-state="READY_NO_MODEL_CALLS"]').waitFor({timeout:12000});
 assert.match(await progressStatus.textContent(),/모델 호출 없음/);
 await page.locator('#meeting-session-summary[data-state="READY_ONLY"]').waitFor({timeout:12000});
 assert.equal(await page.locator('#meeting-progress-stages li[aria-current="step"]').getAttribute("data-stage"),"SETUP");
 assert.equal(await page.locator("#meeting-progress-count").isVisible(),false);
 assert.equal(await page.locator("#meeting-progress-open-record").isDisabled(),true);

 assert.ok((await page.locator("#meeting-progress-detail").textContent()).includes(executionId));
 const progressAge=page.locator("#meeting-progress-age");
 assert.equal(await progressAge.isVisible(),true);
 assert.match(await progressAge.textContent(),/진행 기록 갱신 후 \d+초 · 표시 유효시간 \d+초 남음/);
 assert.equal(await progressAge.getAttribute("title"),"기록 시각 (UTC): "+new Date(workflowStatus.updated_at_utc).toISOString());
 assert.equal(await progressAge.getAttribute("aria-live"),"off");
 workflowStatus.event="STAGE_STARTED";workflowStatus.workflow_stage="INFERENCE";workflowStatus.status="RUNNING";
 await writeFile(workflowStatusPath,JSON.stringify(workflowStatus),"utf8");
 await page.locator("#meeting-progress-refresh").click();
 await page.locator('#meeting-progress-status[data-state="RUNNING"]').waitFor({timeout:12000});
 assert.match(await progressStatus.textContent(),/기록된 진행 단계/);
 assert.match(await progressStatus.textContent(),/모델 응답 수집/);
 workflowStatus.version="MEETING_WORKFLOW_STATUS_2";workflowStatus.event="MODEL_PROGRESS";
 Object.assign(workflowStatus,{agent:"QUANT",phase:"PEER_REVIEW",attempted_calls:5,validated_responses:4});
 await writeFile(workflowStatusPath,JSON.stringify(workflowStatus),"utf8");
 await page.locator("#meeting-progress-refresh").click();
 // The five-second status refresh clears the panel while checking the file.
 // Read the detail, count and stage in the same browser task.
 await page.getByRole("progressbar",{name:"기록된 검증 응답 수"}).waitFor();
 const reviewProgress=await page.waitForFunction(()=>{
  const detail=document.querySelector("#meeting-progress-detail")?.textContent;
  if(!detail?.includes("QUANT · 상호 검토"))return false;
  const bar=document.querySelector("#meeting-progress-count");
  return {detail,value:bar.hidden?null:bar.value,
   stage:document.querySelector('#meeting-progress-stages li[aria-current="step"]')?.dataset.stage};
 });
 const review=await reviewProgress.jsonValue();
 await reviewProgress.dispose();
 assert.match(review.detail,/검증된 응답: 4\/7/);
 assert.equal(review.value,4);
 assert.equal(review.stage,"INFERENCE");

 workflowStatus.updated_at_utc=new Date(Date.now()-6*60000).toISOString();
 await writeFile(workflowStatusPath,JSON.stringify(workflowStatus),"utf8");
 await page.locator("#meeting-progress-refresh").click();
 await page.locator('#meeting-progress-status[data-state="unavailable"]').waitFor({timeout:12000});
 assert.equal(await page.locator("#meeting-progress-detail").textContent(),"");
 assert.equal(await page.locator("#meeting-progress-stages").isVisible(),false);
 assert.equal(await page.locator("#meeting-progress-count").isVisible(),false);

 workflowStatus.version="MEETING_WORKFLOW_STATUS_1";
 assert.equal(await progressAge.isVisible(),false);
 assert.equal(await progressAge.textContent(),"");
 assert.equal(await progressAge.getAttribute("title"),"");
 for(const field of ["agent","phase","attempted_calls","validated_responses"])delete workflowStatus[field];
 workflowStatus.updated_at_utc=new Date().toISOString();workflowStatus.event="WORKFLOW_FINISHED";
 workflowStatus.workflow_stage="COMPLETED";workflowStatus.status="COMPLETED";
 await writeFile(workflowStatusPath,JSON.stringify(workflowStatus),"utf8");
 await page.locator("#meeting-progress-refresh").click();
 await page.locator('#meeting-progress-status[data-state="COMPLETED"]').waitFor({timeout:12000});
 assert.match(await progressStatus.textContent(),/회의 실행 완료 기록/);
 await page.locator('#meeting-session-summary[data-state="RECORD_PENDING"]').waitFor({timeout:12000});
 assert.equal(await page.locator('#meeting-progress-stages li[aria-current="step"]').getAttribute("data-stage"),"COMPLETED");
 assert.equal(await page.locator("#meeting-progress-count").isVisible(),false,"completion without counts must not invent 7/7");

 // Restore the clearly labeled no-call fixture before other pages render.
 workflowStatus.workflow_stage="SETUP";workflowStatus.status="READY_NO_MODEL_CALLS";
 await writeFile(workflowStatusPath,JSON.stringify(workflowStatus),"utf8");
 const canvas=page.locator("#stage canvas");
 await canvas.waitFor();
 assert.ok(await canvas.evaluate(el=>el.width>0&&el.height>0));
 await page.locator('#market-board-status[data-status="READY"]').waitFor({timeout:12000});
 await page.locator('#ops-research[data-level="ok"]').waitFor();
 await page.locator('#commander-votes .vote-card').first().waitFor();
 assert.equal(await page.locator("#commander-votes .vote-card").count(),6);
 // Allow incidental data refreshes but require a run of idle browser frames.
 await page.waitForFunction(()=>{
  if(window.lastClears!==window.stageClears){
   window.lastClears=window.stageClears;
   window.quietFrames=0;
  }
  return window.stageClears>0&&++window.quietFrames>=8;
 },null,{timeout:12000,polling:"raf"});
 const resting=await page.evaluate(()=>window.stageClears);
 await page.locator('button[data-view="commander"]').click();
 await page.waitForFunction(n=>window.stageClears>n,resting,{timeout:6000});
 assert.equal(await page.locator('button[data-view="commander"]').getAttribute("aria-pressed"),"true");
 await page.getByRole("button",{name:"ATLAS",exact:true}).click();
 assert.equal(await page.locator("#selected-name").textContent(),"ATLAS");
 await page.locator("#perf-fps").getByText(/FPS/).waitFor({timeout:12000});
 const baselineScale=await page.locator("#perf-resolution").textContent();
 await page.locator('[data-quality="low"]').click();
 assert.equal(await page.locator('[data-quality="low"]').getAttribute("aria-pressed"),"true");
 const lowerScale=await page.locator("#perf-resolution").textContent();
 assert.notEqual(lowerScale,baselineScale);
 await page.locator('[data-quality="high"]').click();
 assert.equal(await page.locator('[data-quality="high"]').getAttribute("aria-pressed"),"true");
 assert.match(await page.locator("#perf-state").textContent(),/렌더링 중/);
 await page.screenshot({path:path.join(output,"v56-working-3d.png"),fullPage:true});
 // Release this software-rendered scene before the independent meeting scenarios.
 await page.close();

 // Real Chromium DOM rendering of a safe offline seven-stage meeting,
 // including a narrow mobile viewport. No provider calls or trading.
 const phases=["ANALYSIS","ANALYSIS","ANALYSIS","PEER_REVIEW","PEER_REVIEW","PEER_REVIEW","CONCLUSION"];
 const names=["ATLAS","QUANT","GUARDIAN","ATLAS","QUANT","GUARDIAN","COMMANDER"];
 const finished=new Date(Date.now()-60000).toISOString();
 const started=new Date(Date.now()-120000).toISOString();
 const source=new Date(Date.now()-180000).toISOString();
 const transcript={
  version:"AI_MEETING_TRANSCRIPT_VIEW_1",status:"COMPLETED",
  execution_mode:"OFFLINE_FIXTURE",model_inference_performed:false,
  ai_agents_running:false,research_only:true,orders_enabled:false,
  trade_authorization:"DENIED",call_count:7,model:"fixture",
  market_source:"BYBIT_USDT_PERPETUAL_5M",request_sha256:"a".repeat(64),
  source_generated_at_utc:source,started_at_utc:started,generated_at_utc:finished,
  final_verdict:"OBSERVATION_ONLY",workflow_execution_id:executionId,
  transcript:names.map((agent,i)=>({agent,phase:phases[i],
   summary:"Offline fixture stage "+(i+1)+(i===3?" [M01]"+"\nReview detail.".repeat(60):""),concerns:[],verdict:"OBSERVATION_ONLY"}))
 };
 // Identity is enforced by the real server, not a mocked transcript route.
 const storedTranscript={...transcript,version:"AI_MEETING_1"};
 for(const viewport of [{width:1360,height:900},{width:390,height:844}]){
  await writeFile(selectedTranscriptPath,JSON.stringify(storedTranscript),"utf8");
  const identityPage=await context.newPage();
  identityPage.on("pageerror",error=>errors.push(String(error)));
  await identityPage.setViewportSize(viewport);await serveThree(identityPage);
  await identityPage.addInitScript(()=>{
   const schedule=window.setInterval.bind(window);
   window.setInterval=(fn,delay,...args)=>{
    if(delay===60000&&typeof fn==="function"&&String(fn).includes("loadMeeting(true)"))window.__meetingTranscriptPoll=fn;
    return schedule(fn,delay,...args);
   };
  });
  await identityPage.goto(base+"/office3d",{waitUntil:"domcontentloaded"});
  await identityPage.locator('#stage[data-render-ready="true"]').waitFor({timeout:35000});
  await identityPage.locator("#ai-meeting-shortcut").click();
  await identityPage.locator("#ai-meeting-rows p").first().waitFor({timeout:12000});
  assert.equal(await identityPage.locator("#ai-meeting-rows p").count(),7);
  assert.equal(await identityPage.locator("#ai-meeting-source-age").isVisible(),true);
  assert.match(await identityPage.locator("#ai-meeting-source-age").textContent(),/회의 원본 생성: .*원본 생성 후 약 [0-9]+분.*화면 기록 유효 기한/);
  assert.ok((await identityPage.locator("#ai-meeting-source-age").getAttribute("title")).includes(source));

  const fullMeetingDecision=await identityPage.locator("#ai-meeting-decision").textContent();
  for(const [agent,count] of [["ATLAS",2],["QUANT",2],["GUARDIAN",2],["COMMANDER",1],["ALL",7]]){
   await identityPage.getByLabel("발언 보기",{exact:true}).selectOption(agent);
   assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),count);
   assert.equal(await identityPage.locator("#ai-meeting-decision").textContent(),fullMeetingDecision);
   assert.match(await identityPage.locator("#ai-meeting-agent-count").textContent(),/전체 회의 기준/);
  }

  for(const [agent,phase,count] of [["ALL","ANALYSIS",3],["ALL","PEER_REVIEW",3],["ALL","CONCLUSION",1],["QUANT","PEER_REVIEW",1],["COMMANDER","ANALYSIS",0],["ALL","ALL",7]]){
   await identityPage.getByLabel("발언 보기",{exact:true}).selectOption(agent);
   await identityPage.getByLabel("발언 단계",{exact:true}).selectOption(phase);
   assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),count);
   assert.equal(await identityPage.locator("#ai-meeting-decision").textContent(),fullMeetingDecision);
   if(count===0)assert.match(await identityPage.locator("#ai-meeting-agent-count").textContent(),/표시할 발언 없음/);
  }
  await identityPage.getByLabel("발언·우려 검색",{exact:true}).fill("gUaRdIaN");
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),2);
  await identityPage.getByLabel("발언·우려 검색",{exact:true}).fill("ＧＵＡＲＤＩＡＮ");
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),2);
  await identityPage.getByLabel("발언 단계",{exact:true}).selectOption("ANALYSIS");
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),1);
  const searchStatus=identityPage.locator("#ai-meeting-agent-count");
  assert.match(await searchStatus.textContent(),/필터로 숨겨진 검색 결과 1개/);
  assert.match(await searchStatus.textContent(),/검색 결과 1 \/ 2개/);
  await identityPage.getByRole("button",{name:"검색어 유지하고 필터 해제 (2개)",exact:true}).click();
  assert.doesNotMatch(await searchStatus.textContent(),/필터로 숨겨진 검색 결과/);
  assert.match(await searchStatus.textContent(),/검색 결과 2 \/ 2개/);
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").first()
   .evaluate(node=>node===document.activeElement),true);
  assert.equal(await identityPage.locator("#ai-meeting-search").inputValue(),"ＧＵＡＲＤＩＡＮ");
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),2);
  await identityPage.getByLabel("발언·우려 검색",{exact:true}).fill("STAGE   4");
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),1);
  await identityPage.getByLabel("발언 보기",{exact:true}).selectOption("QUANT");
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),0);
  assert.match(await identityPage.locator("#ai-meeting-agent-count").textContent(),/검색어 유지하고 필터 해제/);
  const clearSearchFilters=identityPage.getByRole("button",{name:"검색어 유지하고 필터 해제 (1개)",exact:true});
  await clearSearchFilters.click();
  assert.equal(await identityPage.locator("#ai-meeting-search").inputValue(),"STAGE   4");
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),1);
  assert.equal(await clearSearchFilters.isVisible(),false);
  await identityPage.getByLabel("발언 보기",{exact:true}).selectOption("ATLAS");
  await identityPage.getByLabel("발언 단계",{exact:true}).selectOption("PEER_REVIEW");
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),1);
  await identityPage.getByLabel("발언·우려 검색",{exact:true}).fill("a^$[literal]");
  assert.match(await identityPage.locator("#ai-meeting-agent-count").textContent(),/검색어를 바꾸거나/);
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),0);
  await identityPage.getByRole("button",{name:"필터·검색 초기화",exact:true}).click();
  assert.equal(await identityPage.locator("#ai-meeting-agent-filter").inputValue(),"ALL");
  assert.equal(await identityPage.locator("#ai-meeting-phase-filter").inputValue(),"ALL");
  assert.equal(await identityPage.locator("#ai-meeting-verdict-filter").inputValue(),"ALL");
  assert.equal(await identityPage.locator("#ai-meeting-search").inputValue(),"");
  assert.equal(await identityPage.locator("#ai-meeting-view-reset").isEnabled(),false);
  assert.equal(await identityPage.locator("#ai-meeting-search").evaluate(node=>node===document.activeElement),true);
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),7);
  assert.equal(await identityPage.locator("#ai-meeting-decision").textContent(),fullMeetingDecision);
  await identityPage.getByLabel("발언 보기",{exact:true}).selectOption("ATLAS");
  await identityPage.getByLabel("발언 단계",{exact:true}).selectOption("PEER_REVIEW");
  await identityPage.getByLabel("검토 상태",{exact:true}).selectOption("OBSERVATION_ONLY");
  await identityPage.getByLabel("발언·우려 검색",{exact:true}).fill("stage 4");
  const pollWhileFocused=(locator,eventName=null)=>locator.evaluate((node,eventName)=>{
   const original=window.fetch;let reads=0;
   window.fetch=(...args)=>{if(String(args[0]).endsWith("/api/v1/meeting/transcript"))reads++;return original(...args)};
   try{
    if(eventName==="visibilitychange")document.dispatchEvent(new Event(eventName));
    else if(eventName==="pageshow")window.dispatchEvent(new PageTransitionEvent(eventName,{persisted:true}));
    else if(eventName==="online")window.dispatchEvent(new Event(eventName));
    else window.__meetingTranscriptPoll();
    return {reads,focused:document.activeElement===node};
   }
   finally{window.fetch=original;}
  },eventName);
  assert.deepEqual(await pollWhileFocused(identityPage.locator("#ai-meeting-search")),{reads:0,focused:true});
  for(const id of ["ai-meeting-clear-statement-search","ai-meeting-view-reset","ai-meeting-export-text","ai-meeting-export-json"]){
   await identityPage.locator("#"+id).focus();
   assert.deepEqual(await pollWhileFocused(identityPage.locator("#"+id)),{reads:0,focused:true});
  }
  const conclusionShortcut=identityPage.locator("#ai-meeting-show-conclusion");
  await conclusionShortcut.focus();
  assert.deepEqual(await pollWhileFocused(conclusionShortcut),{reads:0,focused:true});
  const focusedStatement=identityPage.locator("#ai-meeting-rows p:visible").first();
  await focusedStatement.focus();
  assert.deepEqual(await pollWhileFocused(focusedStatement),{reads:0,focused:true});
  const focusedTimelineEntry=identityPage.locator("#ai-meeting-timeline").getByRole("button").first();
  await focusedTimelineEntry.focus();
  assert.deepEqual(await pollWhileFocused(focusedTimelineEntry),{reads:0,focused:true});
  assert.deepEqual(await pollWhileFocused(focusedTimelineEntry,"visibilitychange"),{reads:0,focused:true});
  assert.deepEqual(await pollWhileFocused(focusedTimelineEntry,"pageshow"),{reads:0,focused:true});
  assert.deepEqual(await pollWhileFocused(focusedTimelineEntry,"online"),{reads:0,focused:true});
  await focusedTimelineEntry.click();
  assert.deepEqual(await pollWhileFocused(identityPage.locator("#ai-meeting-linked")),{reads:0,focused:true});
  await identityPage.locator("#ai-meeting-close-linked").click();
  await identityPage.locator("#ai-meeting-summary").focus();
  await Promise.all([
   identityPage.waitForResponse(response=>response.url().endsWith("/api/v1/meeting/transcript")&&response.status()===200),
   identityPage.evaluate(()=>{if(typeof window.__meetingTranscriptPoll!=="function")throw Error("missing registered transcript timer");window.__meetingTranscriptPoll();})
  ]);
  await identityPage.locator('#ai-meeting-status[data-connection="validated"]').waitFor();
  assert.equal(await identityPage.locator("#ai-meeting-agent-filter").inputValue(),"ATLAS");
  assert.equal(await identityPage.locator("#ai-meeting-phase-filter").inputValue(),"PEER_REVIEW");
  assert.equal(await identityPage.locator("#ai-meeting-search").inputValue(),"stage 4");
  assert.equal(await identityPage.locator("#ai-meeting-verdict-filter").inputValue(),"OBSERVATION_ONLY");
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),1);
  for(const eventName of ["visibilitychange","pageshow","online"]){
   await Promise.all([
    identityPage.waitForResponse(response=>response.url().endsWith("/api/v1/meeting/transcript")&&response.status()===200),
    identityPage.evaluate(name=>{
     if(name==="visibilitychange")document.dispatchEvent(new Event(name));
     else window.dispatchEvent(name==="pageshow"?new PageTransitionEvent(name,{persisted:true}):new Event(name));
    },eventName)
   ]);
   await identityPage.locator('#ai-meeting-status[data-connection="validated"]').waitFor();
   assert.equal(await identityPage.locator("#ai-meeting-agent-filter").inputValue(),"ATLAS");
   assert.equal(await identityPage.locator("#ai-meeting-phase-filter").inputValue(),"PEER_REVIEW");
   assert.equal(await identityPage.locator("#ai-meeting-search").inputValue(),"stage 4");
  assert.equal(await identityPage.locator("#ai-meeting-verdict-filter").inputValue(),"OBSERVATION_ONLY");
   assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),1);
  }

  await identityPage.locator("#ai-meeting-refresh").click();
  await identityPage.locator('#ai-meeting-status[data-connection="validated"]').waitFor();
  assert.equal(await identityPage.locator("#ai-meeting-search").inputValue(),"");
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),7);
  const reviewFixture=JSON.parse(JSON.stringify(storedTranscript));
  reviewFixture.transcript[2].verdict="REVIEW_NEEDED";reviewFixture.final_verdict="REVIEW_NEEDED";
  await writeFile(selectedTranscriptPath,JSON.stringify(reviewFixture),"utf8");
  await identityPage.locator("#ai-meeting-refresh").click();
  await identityPage.locator('#ai-meeting-status[data-connection="validated"]').waitFor();
  const reviewDecision=await identityPage.locator("#ai-meeting-decision").textContent();
  const wholeCounts=await identityPage.locator("#ai-meeting-verdict-counts").textContent();
  assert.match(wholeCounts,/총 7개 · 관측 요약 6개 · 추가 검토 필요 1개 · 자료 부족 0개/);

  await identityPage.getByLabel("검토 상태",{exact:true}).selectOption("REVIEW_NEEDED");
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),1);
  await identityPage.getByLabel("발언 보기",{exact:true}).selectOption("QUANT");
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),0);
  assert.equal(await identityPage.locator("#ai-meeting-decision").textContent(),reviewDecision);
  assert.equal(await identityPage.locator("#ai-meeting-verdict-counts").textContent(),wholeCounts);

  const meetingDownload=identityPage.waitForEvent("download");
  await identityPage.getByRole("button",{name:"전체 회의 TXT 저장",exact:true}).click();
  const downloaded=await meetingDownload;
  assert.match(downloaded.suggestedFilename(),/^spacebar-meeting-.*[.]txt$/);
  const exportedMeeting=await readFile(await downloaded.path(),"utf8");
  assert.match(exportedMeeting,/오프라인 테스트 기록 · 실제 AI 실행 아님/);
  assert.match(exportedMeeting,/추가 검토 필요 1개/);
  assert.ok(exportedMeeting.includes(executionId));
  assert.equal((exportedMeeting.match(/\n\[[1-7]\]/g)||[]).length,7);
  for(const statement of reviewFixture.transcript)assert.ok(exportedMeeting.includes(statement.summary));
  const jsonDownload=identityPage.waitForEvent("download");
  await identityPage.getByRole("button",{name:"전체 회의 JSON 저장",exact:true}).click();
  const downloadedJson=await jsonDownload;
  assert.match(downloadedJson.suggestedFilename(),/[.]json$/);
  const archive=JSON.parse(await readFile(await downloadedJson.path(),"utf8"));
  assert.equal(archive.version,"SPACEBAR_MEETING_ARCHIVE_1");assert.equal(archive.orders_enabled,false);
  assert.equal(archive.record.workflow_execution_id,executionId);assert.equal(archive.record.transcript.length,7);
  assert.equal(archive.record.verdict_counts.REVIEW_NEEDED,1);assert.equal(archive.record.execution_mode,"OFFLINE_FIXTURE");
  for(let i=0;i<7;i++)assert.equal(archive.record.transcript[i].summary,reviewFixture.transcript[i].summary);
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),0);
  assert.equal(await identityPage.locator("#ai-meeting-verdict-counts").textContent(),wholeCounts);
  assert.equal(await identityPage.locator("#ai-meeting-show-missing").isEnabled(),false);
  await identityPage.getByLabel("발언·우려 검색",{exact:true}).fill("hidden-by-search");
  await identityPage.getByRole("button",{name:"추가 검토 발언 보기",exact:true}).click();
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),1);
  assert.equal(await identityPage.locator("#ai-meeting-agent-filter").inputValue(),"ALL");
  assert.equal(await identityPage.locator("#ai-meeting-phase-filter").inputValue(),"ALL");
  assert.equal(await identityPage.locator("#ai-meeting-search").inputValue(),"");
  assert.equal(await identityPage.locator("#ai-meeting-verdict-filter").evaluate(node=>node===document.activeElement),true);
  assert.equal(await identityPage.locator("#ai-meeting-decision").textContent(),reviewDecision);

  await identityPage.getByLabel("발언·우려 검색",{exact:true}).fill("hidden-by-search");
  await identityPage.getByRole("button",{name:"COMMANDER 결론만 보기",exact:true}).click();
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),1);
  assert.equal(await identityPage.locator("#ai-meeting-agent-filter").inputValue(),"COMMANDER");
  assert.equal(await identityPage.locator("#ai-meeting-phase-filter").inputValue(),"CONCLUSION");
  assert.equal(await identityPage.locator("#ai-meeting-verdict-filter").inputValue(),"ALL");
  assert.equal(await identityPage.locator("#ai-meeting-search").inputValue(),"");
  assert.equal(await identityPage.locator("#ai-meeting-phase-filter").evaluate(node=>node===document.activeElement),true);
  assert.equal(await identityPage.locator("#ai-meeting-decision").textContent(),reviewDecision);
  assert.equal(await identityPage.locator("#ai-meeting-verdict-counts").textContent(),wholeCounts);

  await identityPage.getByRole("button",{name:"필터·검색 초기화",exact:true}).click();
  assert.equal(await identityPage.locator("#ai-meeting-verdict-filter").inputValue(),"ALL");
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),7);
  reviewFixture.transcript[0].verdict="INSUFFICIENT_DATA";reviewFixture.final_verdict="INSUFFICIENT_DATA";
  await writeFile(selectedTranscriptPath,JSON.stringify(reviewFixture),"utf8");
  await identityPage.locator("#ai-meeting-refresh").click();
  await identityPage.locator('#ai-meeting-status[data-connection="validated"]').waitFor();
  await identityPage.getByLabel("발언 보기",{exact:true}).selectOption("COMMANDER");
  await identityPage.getByRole("button",{name:"자료 부족 발언 보기",exact:true}).click();
  assert.equal(await identityPage.locator("#ai-meeting-rows p:visible").count(),1);
  assert.equal(await identityPage.locator("#ai-meeting-verdict-filter").inputValue(),"INSUFFICIENT_DATA");
  assert.equal(await identityPage.locator("#ai-meeting-agent-filter").inputValue(),"ALL");
  await writeFile(selectedTranscriptPath,JSON.stringify(storedTranscript),"utf8");
  await identityPage.locator("#ai-meeting-refresh").click();
  await identityPage.locator('#ai-meeting-status[data-connection="validated"]').waitFor();
  assert.ok((await identityPage.locator("#ai-meeting-status").textContent()).includes("실행 ID: "+executionId));
  assert.match(await identityPage.locator("#ai-meeting-status").textContent(),/실제 AI 실행 아님/);
  workflowStatus.updated_at_utc=new Date().toISOString();workflowStatus.status="COMPLETED";workflowStatus.workflow_stage="COMPLETED";
  await writeFile(workflowStatusPath,JSON.stringify(workflowStatus),"utf8");
  await identityPage.locator("#meeting-progress-refresh").click();
  await identityPage.locator('#meeting-progress-status[data-state="COMPLETED"]').waitFor({timeout:12000});
  await identityPage.locator("#meeting-progress-open-record").click();
  await identityPage.locator('#ai-meeting-status[data-connection="validated"]').waitFor({timeout:12000});
  // A periodic refresh can reset the summary between two DOM reads.
  await identityPage.locator('#meeting-session-summary[data-state="LINKED_FIXTURE"]')
   .filter({hasText:/실제 AI 실행 아님/}).waitFor({timeout:12000});

  assert.equal(await identityPage.locator("#ai-meeting-summary").evaluate(node=>node===document.activeElement),true);
  assert.ok((await identityPage.locator("#ai-meeting-selected-run").textContent()).includes(executionId));
  assert.equal(await identityPage.locator("#ai-meeting-clear-selection").isVisible(),true);

  assert.ok((await identityPage.locator("#ai-meeting-status").textContent()).includes("실행 ID: "+executionId));

  for(const invalid of ["c".repeat(32),null]){
   const altered={...storedTranscript};
   if(invalid===null)delete altered.workflow_execution_id;else altered.workflow_execution_id=invalid;
   await writeFile(selectedTranscriptPath,JSON.stringify(altered),"utf8");
   await Promise.all([
    identityPage.waitForResponse(response=>response.url().endsWith("/api/v1/meeting/transcript")&&response.status()===409),
    identityPage.locator("#ai-meeting-refresh").click()
   ]);
   await identityPage.locator('#ai-meeting-status[data-connection="disconnected"]').waitFor({timeout:12000});
   assert.equal(await identityPage.locator("#ai-meeting-rows p").count(),0);
   assert.match(await identityPage.locator("#ai-meeting-status").textContent(),/선택한 실행과 다른 회의 기록/);
   await identityPage.locator('#meeting-session-summary[data-state="RECORD_PENDING"]').waitFor({timeout:12000});
   assert.ok((await identityPage.locator("#ai-meeting-selected-run").textContent()).includes(executionId));
   assert.equal(await identityPage.locator("#ai-meeting-decision").isVisible(),false);
  assert.equal(await identityPage.locator("#ai-meeting-verdict-counts").isVisible(),false);
  assert.equal(await identityPage.locator("#ai-meeting-source-age").isVisible(),false);
  assert.equal(await identityPage.locator("#ai-meeting-source-age").textContent(),"");
  assert.equal(await identityPage.locator("#ai-meeting-review-shortcuts").isVisible(),false);
  assert.equal(await identityPage.locator("#ai-meeting-show-conclusion").isEnabled(),false);
  assert.equal(await identityPage.locator("#ai-meeting-show-review").isEnabled(),false);
  assert.equal(await identityPage.locator("#ai-meeting-show-missing").isEnabled(),false);
  assert.equal(await identityPage.locator("#ai-meeting-verdict-counts").textContent(),"");
   await writeFile(selectedTranscriptPath,JSON.stringify(storedTranscript),"utf8");
   await identityPage.locator("#ai-meeting-refresh").click();
   await identityPage.locator("#ai-meeting-rows p").first().waitFor({timeout:12000});
   assert.ok((await identityPage.locator("#ai-meeting-status").textContent()).includes("실행 ID: "+executionId));
   await identityPage.locator('#meeting-session-summary[data-state="LINKED_FIXTURE"]').waitFor({timeout:12000});
  }
  await identityPage.locator("#ai-meeting-clear-selection").click();
  await identityPage.locator('#ai-meeting-status[data-connection="validated"]').waitFor({timeout:12000});
  assert.equal(await identityPage.locator("#ai-meeting-selected-run").isVisible(),false);
  assert.equal(await identityPage.locator("#ai-meeting-clear-selection").isVisible(),false);
  assert.equal(await identityPage.locator("#ai-meeting-summary").evaluate(node=>node===document.activeElement),true);
  // Clearing the viewer selection must not override the server's execution pin.
  await writeFile(selectedTranscriptPath,JSON.stringify({...storedTranscript,workflow_execution_id:"c".repeat(32)}),"utf8");
  await Promise.all([
   identityPage.waitForResponse(response=>response.url().endsWith("/api/v1/meeting/transcript")&&response.status()===409),
   identityPage.locator("#ai-meeting-refresh").click()
  ]);
  await identityPage.locator('#ai-meeting-status[data-connection="disconnected"]').waitFor({timeout:12000});
  assert.equal(await identityPage.locator("#ai-meeting-rows p").count(),0);
  await writeFile(selectedTranscriptPath,JSON.stringify(storedTranscript),"utf8");
  await identityPage.locator("#ai-meeting-refresh").click();
  await identityPage.locator("#ai-meeting-rows p").first().waitFor({timeout:12000});
  // Simulate clicking before a throttled expiry timer wakes up (desktop and mobile).
  await identityPage.locator("#meeting-progress-refresh").click();
  await identityPage.locator('#meeting-progress-status[data-state="COMPLETED"]').waitFor();
  const expiryClick=await (await identityPage.waitForFunction(()=>{
   const button=document.getElementById("meeting-progress-open-record"),now=Date.now;
   if(button.disabled||document.getElementById("meeting-progress-status").getAttribute("data-state")!=="COMPLETED")return false;
   let transcriptRequests=0;const originalFetch=window.fetch;
   window.fetch=(...args)=>{if(String(args[0]).includes("/api/v1/meeting/transcript"))transcriptRequests++;return originalFetch(...args)};
   try{
    Date.now=()=>now()+300001;
    button.click();
    return {disabled:button.disabled,id:button.dataset.executionId??null,requests:transcriptRequests,
     state:document.getElementById("meeting-progress-status").getAttribute("data-state"),
     summary:document.getElementById("meeting-session-summary").getAttribute("data-state"),
     selected:!document.getElementById("ai-meeting-selected-run").hidden};
   }finally{Date.now=now;window.fetch=originalFetch;}
  })).jsonValue();
  assert.deepEqual(expiryClick,{disabled:true,id:null,requests:0,state:"unavailable",summary:"UNAVAILABLE",selected:false});
  for(const eventName of ["pageshow","online"]){
   await Promise.all([
    identityPage.waitForResponse(response=>response.url().endsWith("/api/v1/meeting/workflow-status")&&response.status()===200),
    identityPage.evaluate(name=>window.dispatchEvent(name==="pageshow"?new PageTransitionEvent("pageshow",{persisted:true}):new Event("online")),eventName)
   ]);
   await identityPage.locator('#meeting-progress-status[data-state="COMPLETED"]').waitFor();
   await identityPage.locator("#meeting-progress-open-record:enabled").waitFor();
  }

  // Reconnect while an older progress response is still pending; replay once.
  let releaseProgress;
  const heldProgress=new Promise(resolve=>{releaseProgress=resolve});
  await identityPage.route("**/api/v1/meeting/workflow-status",async route=>{
   await heldProgress;await route.fulfill({status:503,contentType:"application/json",body:'{"error":"obsolete response"}'});
  },{times:1});
  await Promise.all([
   identityPage.waitForRequest(request=>request.url().endsWith("/api/v1/meeting/workflow-status")),
   identityPage.locator("#meeting-progress-refresh").click()
  ]);
  await identityPage.evaluate(()=>{window.dispatchEvent(new Event("online"));window.dispatchEvent(new Event("online"));});
  const recoveredProgress=identityPage.waitForResponse(response=>response.url().endsWith("/api/v1/meeting/workflow-status")&&response.status()===200);
  releaseProgress();await recoveredProgress;
  // A five-second poll clears the button while loading. Sample it in the
  // same browser task as completion so a new poll cannot split the checks.
  const recoveredRecord=await (await identityPage.waitForFunction(()=>{
   const status=document.getElementById("meeting-progress-status");
   if(status.dataset.state!=="COMPLETED"||!status.getClientRects().length)return false;
   const button=document.getElementById("meeting-progress-open-record");
   return {enabled:button.matches(":enabled"),id:button.dataset.executionId};
  },null,{timeout:12000})).jsonValue();
  assert.deepEqual(recoveredRecord,{enabled:true,id:executionId});
  for(const [code,message] of [[403,/접근 설정/],[429,/조회 요청이 많습니다/],[502,/응답 지연/],[503,/상태 파일/]]){
   await identityPage.route("**/api/v1/meeting/workflow-status",route=>route.fulfill({status:code,contentType:"text/plain",body:"private-server-detail"}));
   await identityPage.locator("#meeting-progress-refresh").click();
   await identityPage.locator('#meeting-progress-status[data-state="unavailable"]').waitFor();
   assert.match(await identityPage.locator("#meeting-progress-status").textContent(),message);
   // Polling can fail just before the manual click, so the streak need not be one.
   // Exact retry boundaries are covered with a controlled clock in the progress script test.
   assert.match(await identityPage.locator("#meeting-progress-status").getAttribute("title"),/^자동 재조회 대기: (10|20|40|60)초 ·/);
   assert.equal(await identityPage.locator("#meeting-progress-retry").isVisible(),true);
   assert.match(await identityPage.locator("#meeting-progress-retry").textContent(),/최소 (10|20|40|60)초/);
   assert.equal(await identityPage.locator("#meeting-progress-refresh").getAttribute("aria-describedby"),"meeting-progress-retry");
   assert.equal(await identityPage.locator("#meeting-progress-open-record").isEnabled(),false);
   assert.equal(await identityPage.locator("#meeting-progress-open-record").getAttribute("data-execution-id"),null);
   assert.equal(await identityPage.locator("#meeting-progress-detail").textContent(),"");
   assert.ok(!(await identityPage.locator("#meeting-progress-status").textContent()).includes("private-server-detail"));
   await identityPage.unroute("**/api/v1/meeting/workflow-status");
   await identityPage.locator("#meeting-progress-refresh").click();
   await identityPage.locator('#meeting-progress-status[data-state="COMPLETED"]').waitFor();
   assert.equal(await identityPage.locator("#meeting-progress-status").getAttribute("title"),"");
   assert.equal(await identityPage.locator("#meeting-progress-retry").isVisible(),false);
   assert.equal(await identityPage.locator("#meeting-progress-retry").textContent(),"");
  }
  await identityPage.getByLabel("발언 보기",{exact:true}).selectOption("QUANT");
  await identityPage.getByLabel("발언 단계",{exact:true}).selectOption("PEER_REVIEW");
  await identityPage.getByLabel("발언·우려 검색",{exact:true}).fill("fixture");
  await context.setOffline(true);
  await identityPage.waitForFunction(()=>document.getElementById("meeting-progress-status").textContent.includes("브라우저 네트워크 연결 없음"));
  await identityPage.waitForFunction(()=>document.getElementById("ai-meeting-status").textContent.includes("브라우저 네트워크 연결 없음"));
  assert.equal(await identityPage.locator("#ai-meeting-agent-controls").isVisible(),false);
  assert.equal(await identityPage.locator("#ai-meeting-agent-filter").inputValue(),"ALL");
  assert.equal(await identityPage.locator("#ai-meeting-phase-filter").inputValue(),"ALL");
  assert.equal(await identityPage.locator("#ai-meeting-verdict-filter").inputValue(),"ALL");
  assert.equal(await identityPage.locator("#ai-meeting-search").inputValue(),"");
  assert.equal(await identityPage.locator("#ai-meeting-search").isEnabled(),false);
  assert.equal(await identityPage.locator("#ai-meeting-view-reset").isEnabled(),false);
  assert.equal(await identityPage.locator("#ai-meeting-rows p").count(),0);
  assert.equal(await identityPage.locator("#ai-meeting-refresh").isEnabled(),false);
  assert.equal(await identityPage.locator("#ai-meeting-export-text").isEnabled(),false);
  assert.equal(await identityPage.locator("#ai-meeting-export-json").isEnabled(),false);
  assert.equal(await identityPage.locator("#ai-meeting-show-conclusion").isEnabled(),false);
  assert.equal(await identityPage.locator("#ai-meeting-decision").isVisible(),false);
  assert.equal(await identityPage.locator("#ai-meeting-verdict-counts").isVisible(),false);
  assert.equal(await identityPage.locator("#ai-meeting-source-age").isVisible(),false);
  assert.equal(await identityPage.locator("#ai-meeting-source-age").textContent(),"");
  assert.equal(await identityPage.locator("#ai-meeting-review-shortcuts").isVisible(),false);
  assert.equal(await identityPage.locator("#ai-meeting-show-review").isEnabled(),false);
  assert.equal(await identityPage.locator("#ai-meeting-show-missing").isEnabled(),false);
  assert.equal(await identityPage.locator("#ai-meeting-verdict-counts").textContent(),"");

  assert.equal(await identityPage.locator("#meeting-progress-refresh").isEnabled(),false);
  assert.equal(await identityPage.locator("#meeting-progress-open-record").isEnabled(),false);
  assert.equal(await identityPage.locator("#meeting-progress-open-record").getAttribute("data-execution-id"),null);
  assert.equal(await identityPage.locator("#meeting-progress-retry").isVisible(),false);
  assert.equal(await identityPage.locator("#meeting-session-summary").getAttribute("data-state"),"UNAVAILABLE");
  await Promise.all([
   identityPage.waitForResponse(response=>response.url().endsWith("/api/v1/meeting/workflow-status")&&response.status()===200),
   identityPage.waitForResponse(response=>response.url().endsWith("/api/v1/meeting/transcript")&&response.status()===200),
   context.setOffline(false)
  ]);
  await identityPage.locator('#meeting-progress-status[data-state="COMPLETED"]').waitFor();
  await identityPage.locator('#ai-meeting-status[data-connection="validated"]').waitFor();
  assert.equal(await identityPage.locator("#ai-meeting-rows p").count(),7);
  await identityPage.locator("#ai-meeting-refresh:enabled").waitFor();
  await identityPage.locator("#meeting-progress-refresh:enabled").waitFor();
  await identityPage.locator("#meeting-progress-open-record:enabled").waitFor();
  workflowStatus.updated_at_utc=new Date().toISOString();workflowStatus.status="READY_NO_MODEL_CALLS";workflowStatus.workflow_stage="SETUP";
  await writeFile(workflowStatusPath,JSON.stringify(workflowStatus),"utf8");
  await identityPage.close();
 }
 await rm(selectedTranscriptPath);
 for(const viewport of [{width:1360,height:900},{width:390,height:844}]){
  const meetingPage=await context.newPage();
  meetingPage.on("pageerror",e=>errors.push(String(e)));
  await meetingPage.setViewportSize(viewport);
  await serveThree(meetingPage);
  let transcriptCalls=0;
  let displayedTranscript=transcript;
  await meetingPage.route("**/api/v1/meeting/transcript",route=>{
   transcriptCalls++;
   return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(displayedTranscript)});
  });
  await meetingPage.goto(base+"/office3d",{waitUntil:"domcontentloaded"});
  await meetingPage.locator('#stage[data-render-ready="true"]').waitFor({timeout:35000});
  await meetingPage.locator('#meeting-progress-status[data-state="READY_NO_MODEL_CALLS"]').waitFor({timeout:12000});
  assert.match(await meetingPage.locator("#meeting-progress-status").textContent(),/모델 호출 없음/);
  await meetingPage.locator("#ai-meeting-shortcut").click();
  assert.equal(await meetingPage.locator("#ai-meeting-panel").evaluate(el=>el.open),true);
  assert.equal(await meetingPage.locator("#ai-meeting-summary").evaluate(el=>el===document.activeElement),true);
  await meetingPage.locator("#ai-meeting-rows p").first().waitFor({timeout:12000});
  assert.equal(await meetingPage.locator("#ai-meeting-rows p").count(),7);
  assert.equal(await meetingPage.locator("#ai-meeting-rows").getAttribute("aria-busy"),"false");
  assert.match(await meetingPage.locator("#ai-meeting-status").textContent(),/실제 AI 실행 아님/);
  assert.equal(await meetingPage.locator("#ai-meeting-status").getAttribute("data-connection"),"validated");
  assert.match(await meetingPage.locator("#ai-meeting-rows p").last().textContent(),/COMMANDER/);
  assert.match(await meetingPage.locator("#ai-meeting-connection-label").textContent(),/검증된 완료 기록 · 오프라인 테스트 · AI 실행 아님/);
  assert.equal(transcriptCalls,1);
  if(viewport.width===390){
   const statementButtons=meetingPage.locator("#ai-meeting-rows").getByRole("button");
   assert.equal(await statementButtons.count(),7);
   for(const button of await statementButtons.all()){
    assert.equal(await button.evaluate(node=>getComputedStyle(node).minHeight),"44px");
    const heading=(await button.textContent()).split("\n")[0];
    assert.equal(await meetingPage.locator("#ai-meeting-rows")
     .getByRole("button",{name:heading+" · 연결 기록 확인",exact:true}).count(),1);
    assert.ok((await button.boundingBox()).height>=44, "meeting statement button must be at least 44px tall");
   }
   const statementSearch=meetingPage.locator("#ai-meeting-search");
   await statementSearch.evaluate(input=>{
    input.dispatchEvent(new CompositionEvent("compositionstart",{bubbles:true}));
    input.value="초기 분석";
    input.dispatchEvent(new InputEvent("input",{bubbles:true,isComposing:true}));
   });
   assert.equal(await statementButtons.count(),7);
   await statementSearch.dispatchEvent("compositionend",{data:"초기 분석"});
   assert.equal(await statementButtons.count(),3);
   await statementSearch.fill("최종 결론");
   assert.equal(await statementButtons.count(),1);
   assert.match(await statementButtons.first().textContent(),/^\[M07\]/);
   await statementSearch.fill("M1 상호 검토");
   assert.equal(await statementButtons.count(),1);
   assert.match(await statementButtons.first().textContent(),/^\[M04\]/);
   await statementSearch.fill("［　Ｍ１　］ 상호 검토");
   assert.equal(await statementButtons.count(),1);
   assert.match(await statementButtons.first().textContent(),/^\[M04\]/);
   await statementSearch.fill("M2 상호 검토");
   assert.equal(await statementButtons.count(),1);
   assert.match(await statementButtons.first().textContent(),/^\[M05\]/);
   await statementSearch.fill("ATLAS 상호 검토");
   assert.equal(await statementButtons.count(),1);
   await statementSearch.fill("상호 검토");
   assert.equal(await statementButtons.count(),3);
   const reviewHeading=(await statementButtons.first().textContent()).split("\n")[0];
   await statementSearch.fill(reviewHeading);
   assert.equal(await statementButtons.count(),1);
   assert.match(await statementButtons.first().textContent(),/^\[M04\]/);
   await statementSearch.fill("M1");
   const quotedHeading=(await meetingPage.locator("#ai-meeting-rows").getByRole("button",{name:/^관련 발언 · \[M04\]/}).textContent()).split("\n")[0];
   await statementSearch.fill(quotedHeading);
   assert.equal(await statementButtons.count(),1);
   assert.match(await statementButtons.first().textContent(),/^\[M04\]/);
   await statementSearch.fill("［Ｍ１］");
   await statementSearch.fill("［　Ｍ１　］");
   const statementRows=meetingPage.locator("#ai-meeting-rows");
   assert.equal(await statementRows.getByRole("button",{name:/^원문 · \[M01\]/}).count(),1);
   assert.equal(await statementRows.getByRole("button",{name:/^관련 발언 · \[M04\]/}).count(),1);
   await statementSearch.press("Enter");
   const searchDetail=meetingPage.locator("#ai-meeting-linked");
   assert.match(await searchDetail.textContent(),/^선택 발언 \[M01\]/);
   assert.equal(await searchDetail.evaluate(node=>node===document.activeElement),true);
   await meetingPage.locator("#ai-meeting-next-linked").click();
   assert.match(await searchDetail.textContent(),/^선택 발언 \[M04\]/);
   await searchDetail.dispatchEvent("keydown",{key:"Escape",isComposing:true});
   assert.equal(await searchDetail.isVisible(),true);
   await searchDetail.press("Escape");
   assert.equal(await searchDetail.isVisible(),false);
   assert.equal(await statementSearch.evaluate(node=>node===document.activeElement),true);
   const viewOriginal=meetingPage.locator("#ai-meeting-search-original");
   assert.equal(await viewOriginal.textContent(),"[M01] 원문 보기");
   await viewOriginal.click();
   assert.match(await searchDetail.textContent(),/^선택 발언 \[M01\]/);
   assert.equal(await searchDetail.evaluate(node=>node===document.activeElement),true);
   await searchDetail.press("Escape");
   assert.equal(await viewOriginal.evaluate(node=>node===document.activeElement),true);
   const speechPhase=meetingPage.locator("#ai-meeting-phase-filter");
   await speechPhase.selectOption("PEER_REVIEW");
   assert.equal(await statementRows.getByRole("button",{name:/^원문/}).count(),0);
   await statementSearch.press("Enter");
   assert.match(await searchDetail.textContent(),/^선택 발언 \[M01\]/);
   assert.equal(await statementSearch.inputValue(),"［　Ｍ１　］");
   assert.equal(await speechPhase.inputValue(),"ALL");
   await searchDetail.press("Escape");
   await speechPhase.selectOption("ANALYSIS");
   await statementSearch.press("Escape");
   assert.equal(await statementSearch.inputValue(),"");
   assert.equal(await speechPhase.inputValue(),"ANALYSIS");
   await speechPhase.selectOption("ALL");
   assert.equal(await statementRows.getByRole("button",{name:/^\[M01\]/}).count(),1);
   assert.equal(await statementRows.getByRole("button",{name:/^\[M04\]/}).count(),1);
   const timelineButtons=meetingPage.locator("#ai-meeting-timeline").getByRole("button");
   assert.equal(await timelineButtons.count(),4);
   for(const button of await timelineButtons.all()){
    assert.ok((await button.boundingBox()).height>=44, "meeting timeline button must be at least 44px tall");
    const label=await button.textContent();
    assert.equal(await meetingPage.locator("#ai-meeting-timeline")
     .getByRole("button",{name:label+" · 상세 보기",exact:true}).count(),1);
   }
   const timelineDetail=meetingPage.locator("#ai-meeting-linked");
   for(const button of [timelineButtons.first(),timelineButtons.last()]){
    await button.click();
    assert.equal(await timelineDetail.evaluate(el=>el===document.activeElement),true);
    const detailBox=await timelineDetail.boundingBox();
    assert.ok(detailBox.y<viewport.height&&detailBox.y+detailBox.height>0);
    assert.equal(await button.getAttribute("aria-pressed"),"true");
    await timelineDetail.press("Escape");
    assert.equal(await button.getAttribute("aria-pressed"),"false");
    assert.equal(await timelineDetail.isVisible(),false);
    assert.equal(await button.evaluate(el=>el===document.activeElement),true);
   }
   await meetingPage.locator("#ai-meeting-comparison > summary").click();
   const pin=meetingPage.locator("#ai-meeting-pin-comparison");
   assert.ok((await pin.boundingBox()).height>=44);
   await pin.click();
   displayedTranscript=structuredClone(transcript);
   displayedTranscript.generated_at_utc=new Date(Date.parse(finished)+1000).toISOString();
   displayedTranscript.transcript[1].verdict="REVIEW_NEEDED";
   displayedTranscript.transcript[1].summary="Updated QUANT evidence";
   displayedTranscript.transcript[6].concerns=["Check volume history"];
   await meetingPage.locator("#ai-meeting-refresh").click();
   await meetingPage.locator("#ai-meeting-comparison-summary").waitFor();
   assert.match(await meetingPage.locator("#ai-meeting-comparison-summary").textContent(),/초기 분석 변경 1건/);
   const evidence=meetingPage.locator("#ai-meeting-comparison-evidence");
   const change=evidence.locator("details").first();
   await meetingPage.locator("#ai-meeting-comparison-agent").selectOption("QUANT");
   await meetingPage.locator("#ai-meeting-comparison-phase").selectOption("ANALYSIS");
   assert.match(await meetingPage.locator("#ai-meeting-comparison-change-count").textContent(),/1 \/ 1건/);
   await meetingPage.locator("#ai-meeting-comparison-toggle-changes").click();
   assert.equal(await change.evaluate(node=>node.open),true);
   assert.match(await change.textContent(),/Updated QUANT evidence/);
   const grid=change.locator("div").first();
   assert.equal(await grid.evaluate(node=>node.scrollWidth<=node.clientWidth+1),true);
   await change.getByRole("button",{name:"[M02] 현재 회의에서 열기",exact:true}).click();
   const linkedStatement=meetingPage.locator('#ai-meeting-rows [data-statement-id="M02"]');
   assert.equal(await timelineDetail.evaluate(node=>node===document.activeElement),true);
   assert.equal(await linkedStatement.evaluate(node=>node.tabIndex),0);
   assert.match(await meetingPage.locator("#ai-meeting-linked").textContent(),/^선택 발언 \[M02\] QUANT/);
   for(const [id,statement] of [["next","M03"],["prev","M02"]]){
    const navigation=meetingPage.locator("#ai-meeting-"+id+"-linked");
    assert.equal(await navigation.textContent(),(id==="prev"?"이전 발언":"다음 발언")+" ["+statement+"]");
    await navigation.click();
    assert.ok((await timelineDetail.textContent()).startsWith("선택 발언 ["+statement+"]"));
    assert.equal(await timelineDetail.evaluate(node=>node===document.activeElement),true);
    const box=await timelineDetail.boundingBox();
    assert.ok(box.y<viewport.height&&box.y+box.height>0);
   }
   await meetingPage.locator("#ai-meeting-close-linked").click();
   const comparisonShortcut=change.getByRole("button",{name:"[M02] 현재 회의에서 열기",exact:true});
   assert.equal(await comparisonShortcut.evaluate(node=>node===document.activeElement),true);
   await comparisonShortcut.click();
   const backToComparison=meetingPage.locator("#ai-meeting-return-comparison");
   const backBox=await backToComparison.boundingBox();
   assert.ok(backBox.y>=-1&&backBox.y+backBox.height<=viewport.height);
   await backToComparison.click();
   assert.equal(await meetingPage.locator("#ai-meeting-linked").isVisible(),false);
   assert.equal(await change.getByRole("button",{name:"[M02] 현재 회의에서 열기",exact:true})
    .evaluate(node=>node===document.activeElement),true);
   await meetingPage.locator('#ai-meeting-rows [data-statement-id="M04"]').click();
   assert.equal(await timelineDetail.evaluate(node=>node===document.activeElement),true);
   const topClose=meetingPage.locator("#ai-meeting-close-linked-top");
   const closeBox=await topClose.boundingBox();
   assert.ok(closeBox.y>=-1&&closeBox.y+closeBox.height<=viewport.height);
   const nextAtTop=meetingPage.locator("#ai-meeting-next-linked-top");
   assert.match(await nextAtTop.textContent(),/M05/);
   const nextBox=await nextAtTop.boundingBox();
   assert.ok(nextBox.y>=-1&&nextBox.y+nextBox.height<=viewport.height);
   await nextAtTop.click();
   assert.match(await timelineDetail.textContent(),/^선택 발언 \[M05\]/);
   await meetingPage.locator("#ai-meeting-prev-linked-top").click();
   assert.match(await timelineDetail.textContent(),/^선택 발언 \[M04\]/);
   await topClose.click();
   assert.equal(await timelineDetail.isVisible(),false);
   assert.equal(await topClose.isVisible(),false);
   await meetingPage.locator('#ai-meeting-rows [data-statement-id="M04"]').click();
   const openedDetail=await timelineDetail.boundingBox();
   assert.ok(openedDetail.height>viewport.height);
   assert.ok(openedDetail.y>=-1&&openedDetail.y<100,"long detail must begin at the top of the viewport");
   await timelineDetail.getByRole("button",{name:"[M01] 초기 분석으로 이동",exact:true}).click();
   assert.match(await timelineDetail.textContent(),/^선택 발언 \[M01\]/);
   assert.equal(await timelineDetail.evaluate(node=>node===document.activeElement),true);
   await meetingPage.locator("#ai-meeting-close-linked").click();
   const reviewRow=meetingPage.locator('#ai-meeting-rows [data-statement-id="M04"]');
   assert.equal(await reviewRow.evaluate(node=>node===document.activeElement),true);
   await reviewRow.click();
   await timelineDetail.getByRole("button",{name:"[M01] 초기 분석으로 이동",exact:true}).click();
   await timelineDetail.getByRole("button",{name:"[M04] 상호 검토로 이동",exact:true}).click();
   assert.match(await timelineDetail.textContent(),/^선택 발언 \[M04\]/);
   assert.equal(await timelineDetail.evaluate(node=>node===document.activeElement),true);
   await meetingPage.locator("#ai-meeting-close-linked").click();
   await meetingPage.locator("#ai-meeting-refresh").click();
   await meetingPage.locator("#ai-meeting-comparison-summary").waitFor();
   assert.equal(await change.evaluate(node=>node.open),true);
   await meetingPage.locator("#ai-meeting-comparison-reset-filters").click();
   assert.equal(await meetingPage.locator("#ai-meeting-comparison-agent").inputValue(),"ALL");
   assert.match(await meetingPage.locator("#ai-meeting-comparison-baseline").textContent(),/고정한 비교 기준/);
   const archive={version:"SPACEBAR_MEETING_ARCHIVE_1",archived_at_utc:finished,research_only:true,
    orders_enabled:false,trade_authorization:"DENIED",process_liveness_verified:false,
    record:{...transcript,verdict_counts:{OBSERVATION_ONLY:7,REVIEW_NEEDED:0,INSUFFICIENT_DATA:0},
     transcript:transcript.transcript.map((statement,index)=>({id:"M0"+(index+1),...statement}))}};
   await meetingPage.locator("#ai-meeting-comparison-import").setInputFiles({
    name:"saved-meeting.json",mimeType:"application/json",buffer:Buffer.from(JSON.stringify(archive)),
   });
   await meetingPage.waitForFunction(()=>document.querySelector("#ai-meeting-comparison-import-status")
    ?.textContent.includes("비교 기준으로 불러왔어요"));
   assert.match(await meetingPage.locator("#ai-meeting-comparison-baseline").textContent(),/저장한 회의록/);
   assert.equal(await meetingPage.locator("#ai-meeting-save-comparison-json").isEnabled(),true);
   await evidence.getByText("우려 사항이 기록된 원문",{exact:true}).click();
   const concern=evidence.getByText("새로 기록된 우려 · Check volume history",{exact:true});
   await concern.click();
   assert.equal(await concern.evaluate(node=>node.parentElement.open),true);
   assert.match(await concern.locator("..").textContent(),/이후 \[M07\] COMMANDER/);
   const laterArchive={...archive,archived_at_utc:displayedTranscript.generated_at_utc,record:{
    ...archive.record,generated_at_utc:displayedTranscript.generated_at_utc,
    verdict_counts:{OBSERVATION_ONLY:6,REVIEW_NEEDED:1,INSUFFICIENT_DATA:0},
    transcript:displayedTranscript.transcript.map((statement,index)=>({id:"M0"+(index+1),...statement})),
   }};
   const file=(name,value)=>({name,mimeType:"application/json",buffer:Buffer.from(JSON.stringify(value))});
   await meetingPage.locator("#ai-meeting-pair-slot-1").setInputFiles(file("later-meeting.json",laterArchive));
   await meetingPage.getByText(/later-meeting.json ·/).waitFor();
   assert.equal(await meetingPage.locator("#ai-meeting-exit-file-pair").isVisible(),false);
   await meetingPage.locator("#ai-meeting-pair-slot-2").setInputFiles(file("earlier-meeting.json",archive));
   await meetingPage.locator("#ai-meeting-exit-file-pair").waitFor();
   assert.match(await meetingPage.locator("#ai-meeting-comparison-result").textContent(),/저장한 회의록 JSON 두 개/);
   assert.equal(await evidence.getByRole("button",{name:"[M02] 현재 회의에서 열기",exact:true}).count(),0);
   await meetingPage.locator("#ai-meeting-pair-remove-2").click();
   assert.match(await meetingPage.locator("#ai-meeting-pair-info-1").textContent(),/later-meeting.json/);
   assert.equal(await meetingPage.locator("#ai-meeting-pair-info-2").textContent(),"선택한 파일 없음");
   await meetingPage.locator("#ai-meeting-import-pair").setInputFiles([
    file("quick-later.json",laterArchive),file("quick-earlier.json",archive),
   ]);
   await meetingPage.getByText(/quick-earlier.json ·/).waitFor();
   await meetingPage.locator("#ai-meeting-exit-file-pair").click();
   assert.match(await meetingPage.locator("#ai-meeting-comparison-baseline").textContent(),/저장한 회의록/);
  }
  const expectedBeforeExpiry=viewport.width===390?3:1;
  assert.equal(transcriptCalls,expectedBeforeExpiry);
  const label=viewport.width<500?"mobile":"desktop";
  await meetingPage.screenshot({path:path.join(output,"meeting-"+label+".png"),fullPage:true});
  // A validated historical transcript must fail closed if its source expires.
  await meetingPage.evaluate(()=>{
   window.__meetingRealNow=Date.now;
   Date.now=()=>window.__meetingRealNow()+9*60*60*1000;
   document.dispatchEvent(new Event("visibilitychange"));

  });
  // Await the foreground refresh with the clock still advanced.
  await meetingPage.waitForFunction(()=>
   document.querySelector("#ai-meeting-status")?.getAttribute("data-connection")==="disconnected"&&
   document.querySelector("#ai-meeting-rows")?.getAttribute("aria-busy")==="false");
  assert.equal(await meetingPage.locator("#ai-meeting-rows p").count(),0,
   "expired transcript must be cleared");
  assert.equal(await meetingPage.locator("#ai-meeting-comparison-evidence").isVisible(),false);
  assert.equal(await meetingPage.locator("#ai-meeting-status").getAttribute("data-connection"),"disconnected",
   "expired transcript must not remain validated");
  assert.match(await meetingPage.locator("#ai-meeting-status").textContent(),/회의 원본 오래됨 또는 시각 오류/);
  assert.equal(await meetingPage.locator("#ai-meeting-status").getAttribute("data-reason"),"request-failed");
  assert.match(await meetingPage.locator("#ai-meeting-connection-label").textContent(),/요청 실패/);
  assert.equal(transcriptCalls,expectedBeforeExpiry+1,"foreground expiry must fetch exactly once");
  await meetingPage.evaluate(()=>{Date.now=window.__meetingRealNow;delete window.__meetingRealNow});
  // Refresh after expiry must restore a validated transcript.
  // Verify a real user click reloads the completed meeting rather than
  // retaining old rows; a failed second reload must fail closed.
  await meetingPage.locator("#ai-meeting-refresh").click();
  await meetingPage.waitForFunction(()=>document.querySelectorAll("#ai-meeting-rows p").length===7&&
   document.querySelector("#ai-meeting-status")?.getAttribute("data-connection")==="validated");
  assert.equal(await meetingPage.locator("#ai-meeting-status").getAttribute("data-connection"),"validated");
  assert.match(await meetingPage.locator("#ai-meeting-status").textContent(),/실제 AI 실행 아님/,
   "refresh after expiry must restore the verified offline provenance label");
  assert.match(await meetingPage.locator("#ai-meeting-rows p").last().textContent(),/COMMANDER/,
   "refresh after expiry must restore the complete meeting conclusion");
  assert.equal(await meetingPage.locator("#ai-meeting-status").getAttribute("data-reason"),"none");
  assert.match(await meetingPage.locator("#ai-meeting-connection-label").textContent(),/검증된 완료 기록 · 오프라인 테스트 · AI 실행 아님/);
  assert.equal(transcriptCalls,expectedBeforeExpiry+2,"manual refresh must fetch exactly once");
  // Exercise the actual handler used by Safari's back/forward cache restore.
  await meetingPage.evaluate(()=>window.dispatchEvent(new PageTransitionEvent("pageshow",{persisted:true})));
  await meetingPage.waitForFunction(()=>
   document.querySelector("#ai-meeting-status")?.getAttribute("data-connection")==="validated"&&
   document.querySelector("#ai-meeting-rows")?.getAttribute("aria-busy")==="false");
  assert.equal(transcriptCalls,expectedBeforeExpiry+3,"cached page restoration must refresh exactly once");
  assert.equal(await meetingPage.locator("#ai-meeting-rows p").count(),7);

  assert.equal(await meetingPage.locator("#ai-meeting-refresh").isDisabled(),false);
  await meetingPage.route("**/api/v1/meeting/transcript",route=>{
   transcriptCalls++;
   return route.fulfill({status:503,contentType:"application/json",
    body:JSON.stringify({error:"unavailable"})});
  });
  await meetingPage.locator("#ai-meeting-refresh").click();
  await meetingPage.waitForFunction(()=>
   document.querySelector("#ai-meeting-status")?.textContent?.includes("회의 미연결"));
  assert.equal(await meetingPage.locator("#ai-meeting-rows p").count(),0);
  assert.equal(await meetingPage.locator("#ai-meeting-status").getAttribute("data-connection"),"disconnected");
  assert.equal(await meetingPage.locator("#ai-meeting-rows p").count(),0,"failed reload must clear stale meeting rows");
  assert.equal(transcriptCalls,expectedBeforeExpiry+4);
  assert.equal(await meetingPage.locator("#ai-meeting-status").getAttribute("data-reason"),"request-failed");
  assert.equal(await meetingPage.locator("#ai-meeting-rows").getAttribute("aria-busy"),"false");
  assert.match(await meetingPage.locator("#ai-meeting-connection-label").textContent(),/요청 실패/);
  assert.equal(await meetingPage.locator("#ai-meeting-refresh").isDisabled(),false);
  // Non-Error rejections must show a useful fallback, not "undefined".
  await meetingPage.evaluate(()=>{window.fetch=()=>Promise.reject(null)});
  await meetingPage.locator("#ai-meeting-refresh").click();
  await meetingPage.waitForFunction(()=>document.querySelector("#ai-meeting-status")?.textContent?.includes("회의 기록 서버에 연결하지 못했습니다"));
  assert.equal(await meetingPage.locator("#ai-meeting-rows p").count(),0);
  assert.equal(await meetingPage.locator("#ai-meeting-status").getAttribute("data-reason"),"request-failed");
  assert.doesNotMatch(await meetingPage.locator("#ai-meeting-status").textContent(),/undefined|null/);
  assert.equal(await meetingPage.locator("#ai-meeting-refresh").isDisabled(),false);
  await meetingPage.close();
 }
 // A slow transcript must time out and allow the user to retry safely.
 const stalled=await context.newPage();
 await serveThree(stalled);
 let stallRequests=0;
 await stalled.route("**/api/v1/meeting/transcript",async route=>{
  stallRequests++;
  if(stallRequests===1){
   await new Promise(resolve=>setTimeout(resolve,6500));
   try{await route.fulfill({status:503,body:"late response"});}catch(_){}
   return;
  }
  await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(transcript)});
 });
 await stalled.goto(base+"/office3d",{waitUntil:"domcontentloaded"});
 // Wait for a completed failed request, not the initial disconnected placeholder.
 // Depending on routing timing, the delayed 503 may surface as a provider error
 // rather than AbortError; both must fail closed and leave retry available.
 await stalled.waitForFunction(()=>{
  const s=document.querySelector("#ai-meeting-status");
  const b=document.querySelector("#ai-meeting-refresh");
  return s?.getAttribute("data-connection")==="disconnected"&&
   s.textContent.includes("회의 미연결")&&b&&!b.disabled;
 },null,{timeout:15000});
 assert.equal(stallRequests,1,"timeout scenario must issue exactly one initial request");
 assert.equal(await stalled.locator("#ai-meeting-refresh").isDisabled(),false);
 assert.match(await stalled.locator("#ai-meeting-status").textContent(),/회의 미연결/);
 assert.equal(await stalled.locator("#ai-meeting-rows p").count(),0);
 assert.equal(await stalled.locator("#ai-meeting-status").getAttribute("data-connection"),"disconnected",
  "timed-out transcript must not be marked validated");
 await stalled.locator("#ai-meeting-panel").evaluate(el=>{el.open=true});
 await stalled.locator("#ai-meeting-refresh").click();
 await stalled.waitForFunction(()=>document.querySelectorAll("#ai-meeting-rows p").length===7,null,{timeout:12000});
 assert.equal(stallRequests,2);
 assert.equal(await stalled.locator("#ai-meeting-status").getAttribute("data-connection"),"validated",
  "successful retry must restore validated connection");
 await stalled.waitForTimeout(1800);
 assert.equal(await stalled.locator("#ai-meeting-rows p").count(),7,
  "late response must not erase the successful retry");
 assert.equal(await stalled.locator("#ai-meeting-status").getAttribute("data-connection"),"validated",
  "late failure must not downgrade the successful retry");
 assert.match(await stalled.locator("#ai-meeting-status").textContent(),/실제 AI 실행 아님/);
 await stalled.close();

 // An in-flight refresh must immediately clear stale votes and disable
 // duplicate requests until the new response is validated.
 const pendingMeeting=await context.newPage();
 await serveThree(pendingMeeting);
 let pendingCalls=0;
 let releasePending, notifyPending;
 const pendingStarted=new Promise(resolve=>{notifyPending=resolve});
 const pendingGate=new Promise(resolve=>{releasePending=resolve});
 await pendingMeeting.route("**/api/v1/meeting/transcript",async route=>{
  pendingCalls++;
  if(pendingCalls===2){
   notifyPending();
   await pendingGate;
  }
  return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(transcript)});
 });
 await pendingMeeting.goto(base+"/office3d",{waitUntil:"domcontentloaded"});
 await pendingMeeting.waitForFunction(()=>document.querySelectorAll("#ai-meeting-rows p").length===7);
 await pendingMeeting.locator("#ai-meeting-panel").evaluate(el=>{el.open=true});
 await pendingMeeting.locator("#ai-meeting-refresh").click();
 await pendingMeeting.waitForFunction(()=>document.querySelector("#ai-meeting-refresh")?.disabled===true);
 await Promise.race([pendingStarted,pendingMeeting.waitForResponse("**/api/v1/meeting/transcript",{timeout:3000})]);
 assert.equal(await pendingMeeting.locator("#ai-meeting-refresh").isDisabled(),true);
 assert.equal(await pendingMeeting.locator("#ai-meeting-rows p").count(),0);
 assert.match(await pendingMeeting.locator("#ai-meeting-status").textContent(),/확인 중/);
 await pendingMeeting.locator("#ai-meeting-refresh").evaluate(el=>el.click());
 assert.equal(pendingCalls,2,"duplicate refresh must not start a third request");
 releasePending();
 await pendingMeeting.waitForFunction(()=>document.querySelectorAll("#ai-meeting-rows p").length===7);
 assert.equal(await pendingMeeting.locator("#ai-meeting-refresh").isDisabled(),false);
 assert.equal(pendingCalls,2);
 await pendingMeeting.close();

 // Malformed meeting data must not appear as a valid completed session.
 const badMeeting=await context.newPage();
 await serveThree(badMeeting);
 await badMeeting.route("**/api/v1/meeting/transcript",route=>route.fulfill({
  status:200,contentType:"application/json",
  body:JSON.stringify({...transcript,orders_enabled:true})
 }));
 await badMeeting.goto(base+"/office3d",{waitUntil:"domcontentloaded"});
 await badMeeting.waitForFunction(()=>document.querySelector("#ai-meeting-status")?.textContent?.includes("회의 미연결"),{timeout:12000});
 assert.equal(await badMeeting.locator("#ai-meeting-rows p").count(),0);
 assert.equal(await badMeeting.locator("#ai-meeting-refresh").isDisabled(),false,
  "invalid transcript must allow manual retry");
 assert.equal(await badMeeting.locator("#ai-meeting-status").getAttribute("data-connection"),"disconnected",
  "unsafe transcript must not be marked validated");
 await badMeeting.close();

 // Even a completed transcript must not display if approval flags contradict
 // the read-only research contract, regardless of the HTTP 200 response.
 const unsafeApproval=await context.newPage();
 await serveThree(unsafeApproval);
 await unsafeApproval.route("**/api/v1/meeting/transcript",route=>route.fulfill({
  status:200,contentType:"application/json",
  body:JSON.stringify({...transcript,live_trading_approved:true})
 }));
 await unsafeApproval.goto(base+"/office3d",{waitUntil:"commit",timeout:45000});
 await unsafeApproval.waitForFunction(()=>document.querySelector("#ai-meeting-status")?.getAttribute("data-connection")==="disconnected"&&document.querySelector("#ai-meeting-status")?.textContent?.includes("회의 미연결"));
 assert.equal(await unsafeApproval.locator("#ai-meeting-rows p").count(),0);
 assert.equal(await unsafeApproval.locator("#ai-meeting-status").getAttribute("data-reason"),"request-failed");
 await unsafeApproval.close();

 // HTTP 200 with a non-completed meeting must never be displayed as a result.
 const incompleteMeeting=await context.newPage();
 await serveThree(incompleteMeeting);
 await incompleteMeeting.route("**/api/v1/meeting/transcript",route=>route.fulfill({
  status:200,contentType:"application/json",
  body:JSON.stringify({...transcript,status:"RUNNING"})
 }));
 // CI may delay DOMContentLoaded under load; wait for the application result below.
 await incompleteMeeting.goto(base+"/office3d",{waitUntil:"commit",timeout:45000});
 await incompleteMeeting.waitForFunction(()=>
  document.querySelector("#ai-meeting-status")?.textContent?.includes("회의 미연결"));
 assert.equal(await incompleteMeeting.locator("#ai-meeting-rows p").count(),0,
  "non-completed meeting must not render transcript rows");
 assert.equal(await incompleteMeeting.locator("#ai-meeting-status").getAttribute("data-connection"),"disconnected");
 assert.equal(await incompleteMeeting.locator("#ai-meeting-refresh").isDisabled(),false);
 await incompleteMeeting.close();

 // A provider outage and hostile text must never be mistaken for a live
 // meeting or executed as HTML in the actual Chromium document.
 const unavailableMeeting=await context.newPage();
 await serveThree(unavailableMeeting);
 await unavailableMeeting.route("**/api/v1/meeting/transcript",route=>route.fulfill({
  status:503,contentType:"application/json",
  body:JSON.stringify({error:"meeting_unavailable",orders_enabled:false})
 }));
 await unavailableMeeting.goto(base+"/office3d",{waitUntil:"domcontentloaded"});
 await unavailableMeeting.waitForFunction(()=>
  document.querySelector("#ai-meeting-status")?.textContent?.includes("회의 미연결"));
 assert.equal(await unavailableMeeting.locator("#ai-meeting-rows p").count(),0);
 assert.equal(await unavailableMeeting.locator("#ai-meeting-refresh").isDisabled(),false,
  "provider outage must leave retry available");
 assert.equal(await unavailableMeeting.locator("#ai-meeting-status").getAttribute("data-connection"),"disconnected",
  "provider outage must remain disconnected");
 await unavailableMeeting.close();

 const textMeeting=await context.newPage();
 await serveThree(textMeeting);
 await textMeeting.route("**/api/v1/meeting/transcript",route=>route.fulfill({
  status:200,contentType:"application/json",
  body:JSON.stringify({...transcript,transcript:transcript.transcript.map((entry,i)=>
   i===0?{...entry,summary:'<img src=x onerror=alert(1)>'}:entry)})
 }));
 await textMeeting.goto(base+"/office3d",{waitUntil:"domcontentloaded"});
 await textMeeting.waitForFunction(()=>
  document.querySelectorAll("#ai-meeting-rows p").length===7);
 assert.equal(await textMeeting.locator("#ai-meeting-rows img").count(),0);
 assert.match(await textMeeting.locator("#ai-meeting-rows p").first().textContent(),/<img src=x/);
 await textMeeting.close();

 // Old or contradictory meeting snapshots must be rejected in the actual
 // browser, even when the HTTP endpoint returns 200.
 for(const [reason,mutate] of [
  ["stale-source",d=>({...d,source_generated_at_utc:new Date(Date.now()-9*3600000).toISOString()})],
  ["future-finish",d=>({...d,generated_at_utc:new Date(Date.now()+600000).toISOString()})],
  ["future-source",d=>({...d,source_generated_at_utc:new Date(Date.now()+600000).toISOString()})],
  ["reversed-timeline",d=>({...d,started_at_utc:new Date(Date.now()+120000).toISOString()})],
  ["contradictory-verdict",d=>({...d,final_verdict:"REVIEW_NEEDED"})],
  ["missing-completed-status",d=>({...d,status:undefined})],
  ["false-completed-status",d=>({...d,status:false})]
 ]){
  const invalid=await context.newPage();
  await serveThree(invalid);
  await invalid.route("**/api/v1/meeting/transcript",route=>route.fulfill({
   status:200,contentType:"application/json",body:JSON.stringify(mutate(transcript))
  }));
  await invalid.goto(base+"/office3d",{waitUntil:"domcontentloaded"});
  try{
   await invalid.waitForFunction(()=>{
    const value=document.querySelector("#ai-meeting-status")?.textContent||"";
    return value.includes("회의 미연결")||value.includes("최종 상태:");
   },null,{timeout:12000});
  }catch(error){
   const diagnostic=await invalid.evaluate(()=>({
    status:document.querySelector("#ai-meeting-status")?.textContent||"missing",
    readyState:document.readyState,
    rows:document.querySelectorAll("#ai-meeting-rows p").length
   }));
   throw Error(reason+": meeting status never settled: "+JSON.stringify(diagnostic)+"; "+error.message);
  }
  const invalidStatus=await invalid.locator("#ai-meeting-status").textContent();
  assert.match(invalidStatus,/회의 미연결/,reason+": unexpected status: "+invalidStatus);
  assert.equal(await invalid.locator("#ai-meeting-rows p").count(),0,reason);
  await invalid.close();
 }

 // Broken API payloads and unexpected network failures must fail closed,
 // not leak a half-rendered meeting or crash the browser.
 for(const reason of ["malformed-json","network-error","oversized-body"]){
  const broken=await context.newPage();
  broken.on("pageerror",e=>errors.push(String(e)));
  await serveThree(broken);
  await broken.route("**/api/v1/meeting/transcript",route=>{
   if(reason==="network-error")return route.abort("failed");
   const body=reason==="malformed-json"?"{not valid JSON":("x".repeat(65537));
   return route.fulfill({status:200,contentType:"application/json",body});
  });
  await broken.goto(base+"/office3d",{waitUntil:"domcontentloaded"});
  await broken.waitForFunction(()=>
   document.querySelector("#ai-meeting-status")?.textContent?.includes("회의 미연결"));
  assert.equal(await broken.locator("#ai-meeting-rows p").count(),0,reason);
  await broken.close();
 }

 // Block a research request: the next navigation must not preserve old votes
 // or a fabricated market chart.
 const disconnected=await context.newPage();
 await serveThree(disconnected);
 await disconnected.route("**/api/v1/agents",route=>route.fulfill({
  status:503,contentType:"application/json",
  body:JSON.stringify({error:"feed_not_ready",orders_enabled:false})
 }));
 await disconnected.goto(base+"/office3d",{waitUntil:"domcontentloaded"});
 await disconnected.locator('#stage[data-render-ready="true"]').waitFor({timeout:35000});
 await disconnected.locator('#ops-research[data-level="error"]').waitFor({timeout:12000});
 assert.equal(await disconnected.locator("#commander-decision").textContent(),
              "WAIT · 주문 승인 아님");
 assert.equal(await disconnected.locator('#market-board-status').getAttribute("data-status"),"BLOCKED");
 await disconnected.screenshot({path:path.join(output,"v56-disconnected-3d.png"),fullPage:true});

 // CDN module failure exercises the independent classic-script watchdog and
 // explicit link to the still-working CSS 2.5D dashboard.
 const fallback=await context.newPage();
 await fallback.route(moduleURL,route=>route.abort());
 await fallback.goto(base+"/office3d",{waitUntil:"domcontentloaded"});
 await fallback.locator('#webgl-fallback[data-visible="true"]').waitFor({timeout:20000});
 assert.equal(await fallback.locator("#webgl-fallback a").getAttribute("href"),"/dashboard");
 await fallback.screenshot({path:path.join(output,"v56-webgl-fallback.png"),fullPage:true});
 const homepage=await (await fetch(base+"/dashboard")).text();
 assert.ok(homepage.includes('id="trading-room"'));
 const res=await fetch(base+"/office3d",{method:"POST",body:'{"BUY":true}'});
 assert.equal(res.status,405);
 assert.equal(errors.length,0,"Unexpected JS page errors: "+errors.join(" | "));
 console.log("V56 Chromium 3D, controls, fail-closed feed, 2.5D fallback: PASS");
}
try{
 await smoke();
}catch(error){
 console.error("V56 browser smoke failed",error);
 if(server)console.error("API stderr (last 8192 chars):",apiStderr||"(no stderr captured)");
 process.exitCode=1;
}finally{
 if(browser)await browser.close();
 if(server&&!server.killed)server.kill("SIGTERM");
 await rm(runDir,{recursive:true,force:true});
}
