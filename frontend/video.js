(()=>{
"use strict";
const $ = id => document.getElementById(id);
let task = "", ready = false, generation = 0, busy = false;
let songFromCover = null, sourceReady = false, rendering = false, canRenderSource = false;
const base = "/local/video";
async function parseResponse(response, stage) {
  const raw=await response.text();
  let data;
  try { data=JSON.parse(raw); }
  catch { throw new Error(stage+"：HTTP "+response.status+" · 接口未返回有效 JSON，请查看本机启动窗口日志"); }
  if (!response.ok) throw new Error(stage+"：HTTP "+response.status+" · "+(typeof data.detail==="string"?data.detail:"接口请求失败"));
  return data;
}
async function call(path, {method="GET", body, header, key, apiBase} = {}) {
  const headers = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (header && key) headers[header] = key;
  if (apiBase) headers[header === "X-H3-Key" ? "X-H3-Base" : "X-Text-Base"] = apiBase;
  const response = await fetch(base + path, {method, headers, body: body === undefined ? undefined : JSON.stringify(body)});
  return parseResponse(response, method+" "+path);
}
const status = message => { $("status").textContent = message; };
const publishStatus = message => { $("publishStatus").textContent = message; };
const h3 = () => ({header:"X-H3-Key", key:$("h3key").value.trim(), apiBase:$("h3Base").value.trim()});
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
let configLoaded = false, saveQueue = Promise.resolve(), savedConfig = null;
const configFields = ["h3Base","h3key","textBase","textKey","textModel","openId","douyinToken"];
const configStatus = message => { $("videoConfigStatus").textContent = message; $("douyinConfigStatus").textContent = message; };
function snapshot() {
  return {h3_base:$("h3Base").value.trim(), text_base:$("textBase").value.trim(),
          text_model:$("textModel").value.trim(), h3_key:$("h3key").value.trim()||null,
          text_key:$("textKey").value.trim()||null, douyin_open_id:$("openId").value.trim(),
          douyin_token:$("douyinToken").value.trim()||null};
}
function showSaved(c) {
  savedConfig=c;
  const h3Same=$("h3Base").value.trim().replace(/\/+$/,"")===c.h3_base;
  const textSame=$("textBase").value.trim().replace(/\/+$/,"")===c.text_base;
  $("h3key").placeholder=h3Same&&c.h3_configured?"已配置 Key（留空继续使用）":"请输入 H3 API Key";
  $("textKey").placeholder=textSame&&c.text_configured?"已配置 Key（留空继续使用）":"请输入文本 API Key";
  $("douyinToken").placeholder=$("openId").value.trim()===c.douyin_open_id&&c.douyin_configured?"已配置 Token（留空继续使用）":"请输入当前账号的 Access Token";
}
function saveConfig(clearKind) {
  const data=snapshot();
  if (clearKind==="h3") {data.clear_h3_key=true;data.h3_key=null;}
  if (clearKind==="text") {data.clear_text_key=true;data.text_key=null;}
  if (clearKind==="douyin") {data.clear_douyin_token=true;data.douyin_token=null;}
  const execute=async()=>{
    if (!configLoaded) throw new Error("本机模型配置尚未加载成功，请刷新页面");
    const c=await call("/config",{method:"POST",body:data});
    if (data.h3_key&&$("h3key").value.trim()===data.h3_key) $("h3key").value="";
    if (data.text_key&&$("textKey").value.trim()===data.text_key) $("textKey").value="";
    if (clearKind==="h3") $("h3key").value="";
    if (clearKind==="text") $("textKey").value="";
    if (data.douyin_token&&$("douyinToken").value.trim()===data.douyin_token&&$("openId").value.trim()===data.douyin_open_id) $("douyinToken").value="";
    if (clearKind==="douyin"&&$("openId").value.trim()===data.douyin_open_id) $("douyinToken").value="";
    showSaved(c);
    configStatus("已保存到本机，下次启动自动恢复。");
    return c;
  };
  const result=saveQueue.then(execute);
  saveQueue=result.catch(()=>{});
  return result.catch(e=>{configStatus("未保存："+e.message);throw e;});
}
for(const id of configFields) {
  $(id).addEventListener("change",()=>{if(configLoaded) saveConfig().catch(()=>{});});
}
$("saveVideoConfig").onclick=()=>saveConfig().catch(()=>{});
$("saveDouyinConfig").onclick=()=>saveConfig().catch(()=>{});
$("clearDouyinToken").onclick=()=>{if(confirm("清除当前抖音账号的已保存 Access Token？")) saveConfig("douyin").catch(()=>{});};
$("clearH3Key").onclick=()=>{if(confirm("清除当前地址的已保存视频 Key？")) saveConfig("h3").catch(()=>{});};
$("clearTextKey").onclick=()=>{if(confirm("清除当前地址的已保存文本 Key？")) saveConfig("text").catch(()=>{});};
const configReady=call("/config").then(c=>{
  $("h3Base").value=c.h3_base; $("textBase").value=c.text_base; $("textModel").value=c.text_model;
  $("openId").value=c.douyin_open_id||"";
  configLoaded=true; showSaved(c);
  configStatus("本机配置已加载。");
}).catch(e=>configStatus("读取配置失败："+e.message)).finally(()=>{
  for(const id of [...configFields,"saveVideoConfig","clearH3Key","clearTextKey","saveDouyinConfig","clearDouyinToken"]) $(id).disabled=false;
});
for(const id of [...configFields,"saveVideoConfig","clearH3Key","clearTextKey","saveDouyinConfig","clearDouyinToken"]) $(id).disabled=true;
async function ensureSaved(){
  await configReady;
  return saveConfig();
}
function resetPreview() {
  ready = false; sourceReady = false; canRenderSource=false; $("render").disabled = true; $("previewLoop").disabled=true;
  for (const id of ["loopPreview","mvPreview"]) { const el = $(id); el.pause(); el.removeAttribute("src"); el.load(); el.hidden=true; }
  $("preview").pause();
  $("preview").removeAttribute("src");
  $("preview").load();
  $("preview").hidden = true;
  $("download").hidden = true;
  $("publish").disabled = true;
  publishStatus("");
}
function setBusy(value) {
  busy = value;
  $("generate").disabled = value;
  $("resume").disabled = value;
}
// The prompt textarea is the only text source for paid H3 generation.
$("melancholyPreset").onclick=()=>{
  $("prompt").value="Treat the input image as a completely locked, flat 2D illustration, NOT a 3D scene.\nThe output must look like the original still image with minimal localized animation.\nSTRICT SPATIAL LOCK:\n- Fixed camera and fixed composition.\n- Lock the character's original pixel size, scale, coordinates, and foot positions.\n- The character must NEVER move closer to the viewer, become larger, or shift toward the center of the screen.\n- No camera movement, character translation, scaling, perspective changes, cropping, or reframing.\n- Preserve the original background completely.\nONLY TWO ANIMATIONS ARE ALLOWED:\n1. Extremely subtle, slow mouth opening and closing, as if quietly singing a sorrowful song.\n2. One extremely small upper-body sway from left to right and back to the original pose. Keep both feet and the lower body anchored.\nThe character remains deeply sad and melancholic throughout. No smiling, cheerful expressions, blinking, hand gestures, or head movements.\nPreserve the original character design, facial expression, clothing, proportions, lighting, and colors.\nAll unanimated regions must remain identical to the input image.\nReturn to the exact original pose at the end.\nWhen uncertain, keep the image completely still rather than introduce any additional motion.";
  syncPromptDuration();
  $("h3Audit").hidden=true;
  status("已应用严格忧郁预设，可直接编辑；生成只发送当前输入框原文。");
};
// 提示词里的"N-second video"跟着时长输入同步，避免说 8 秒却写 4-second。
function syncPromptDuration(){
  const raw=Number($("duration").value);
  const seconds=Number.isFinite(raw)?Math.min(15,Math.max(4,Math.round(raw))):4;
  if($("duration").value!==String(seconds))$("duration").value=String(seconds);
  const box=$("prompt");
  box.value=box.value.replace(/\b\d+-second video\b/g, seconds+"-second video");
}
$("duration").addEventListener("input",syncPromptDuration);
$("duration").addEventListener("change",syncPromptDuration);
$("ratio").addEventListener("change",()=>{$("fullBleed").checked=$("ratio").value==="16:9";refreshLayouts();});
for (const id of ["character","background"]) {
  let url;
  $(id).onchange = () => {
    if (url) URL.revokeObjectURL(url);
    const file = $(id).files[0], img = $(id+"Preview");
    img.hidden = !file;
    if (file) { url = URL.createObjectURL(file); img.src = url; }
    refreshLayouts();
  };
}
// Compose actual user images locally; the chosen preview is the exact H3 first frame.
const presets=[
  {id:"left-small",label:"左下 · 小",x:.18,h:.28},
  {id:"left-mid",label:"左下 · 中",x:.18,h:.43},
  {id:"midleft-small",label:"中左下 · 小",x:.34,h:.28},
  {id:"midleft-mid",label:"中左下 · 中",x:.34,h:.43},
  {id:"center-small",label:"正中下 · 小",x:.50,h:.28},
  {id:"center-mid",label:"正中下 · 中",x:.50,h:.43},
  {id:"midright-small",label:"中右下 · 小",x:.66,h:.28},
  {id:"midright-mid",label:"中右下 · 中",x:.66,h:.43},
  {id:"right-small",label:"右下 · 小",x:.82,h:.28},
  {id:"right-mid",label:"右下 · 中",x:.82,h:.43},
];
let layoutRun=0, selectedPreset="midleft-small", selectedFrame="", layoutBusy=false;
function canvasOf(w,h) { const c=document.createElement("canvas");c.width=w;c.height=h;return c; }
function frameSize() {
  const [a,b]=$("ratio").value.split(":").map(Number);
  const unit=Math.max(2,Math.floor(1280/Math.max(a,b)/2)*2);
  return [a*unit,b*unit];
}
async function decodeFile(file) {
  if (!["image/jpeg","image/png","image/webp"].includes(file.type)||file.size>30*1024*1024)
    throw new Error("参考图片格式或大小超限");
  const url=URL.createObjectURL(file), img=new Image();
  try {
    img.src=url;await img.decode();
    if (!img.naturalWidth||!img.naturalHeight) throw new Error("图片无法读取");
    const scale=Math.min(1,2048/Math.max(img.naturalWidth,img.naturalHeight));
    const c=canvasOf(Math.max(1,Math.round(img.naturalWidth*scale)),Math.max(1,Math.round(img.naturalHeight*scale)));
    c.getContext("2d").drawImage(img,0,0,c.width,c.height);return c;
  } finally {URL.revokeObjectURL(url);}
}
function prepareCharacter(c) {
  const ctx=c.getContext("2d",{willReadFrequently:true}),w=c.width,h=c.height;
  const data=ctx.getImageData(0,0,w,h),p=data.data;
  let transparent=false;
  for(let i=3;i<p.length;i+=4) if(p[i]<16){transparent=true;break;}
  let removed=false;
  if(!transparent){
    // Conservative edge-connected removal for a uniform solid backdrop.
    // Never erase interior pixels solely because their color matches.
    const corners=[0,(w-1)*4,(h-1)*w*4,(w*h-1)*4];
    const base=[p[0],p[1],p[2]];
    const near=(i,t)=>Math.max(Math.abs(p[i]-base[0]),Math.abs(p[i+1]-base[1]),Math.abs(p[i+2]-base[2]))<=t;
    if(corners.every(i=>near(i,12))){
      const seen=new Uint8Array(w*h),q=new Int32Array(w*h);let head=0,tail=0;
      const add=(n)=>{if(!seen[n]){seen[n]=1;if(near(n*4,22)){q[tail++]=n;}}};
      for(let x=0;x<w;x++){add(x);add((h-1)*w+x);}
      for(let y=0;y<h;y++){add(y*w);add(y*w+w-1);}
      while(head<tail){const n=q[head++],x=n%w,y=Math.floor(n/w);p[n*4+3]=0;if(x>0)add(n-1);if(x<w-1)add(n+1);if(y>0)add(n-w);if(y<h-1)add(n+w);}
      removed=tail>0&&tail<w*h*.95;
      if(removed)ctx.putImageData(data,0,0);
    }
  }
  const final=ctx.getImageData(0,0,w,h).data;
  let x0=w,y0=h,x1=-1,y1=-1;
  for(let y=0;y<h;y++)for(let x=0;x<w;x++)if(final[(y*w+x)*4+3]>16){
    x0=Math.min(x0,x);y0=Math.min(y0,y);x1=Math.max(x1,x);y1=Math.max(y1,y);
  }
  if(x1<x0)throw new Error("人物图没有可见内容，请换一张透明 PNG");
  const cropped=canvasOf(x1-x0+1,y1-y0+1);
  cropped.getContext("2d").drawImage(c,x0,y0,cropped.width,cropped.height,0,0,cropped.width,cropped.height);
  return {image:cropped,warning:!transparent&&!removed?"人物图未检测到透明背景，请使用透明 PNG；当前预览可能出现人物图的矩形背景。":removed?"已尝试去除纯色背景，请检查预览边缘。":""};
}
function makeFrame(bg,char,preset,w,h){
  const c=canvasOf(w,h),ctx=c.getContext("2d",{alpha:false});
  // Fill canvas by center cover, including source transparency.
  const z=Math.max(w/bg.width,h/bg.height);
  ctx.fillStyle="#202020";ctx.fillRect(0,0,w,h);
  ctx.drawImage(bg,(w-bg.width*z)/2,(h-bg.height*z)/2,bg.width*z,bg.height*z);
  const ch=Math.min(h*preset.h,w*.85*char.height/char.width),cw=ch*char.width/char.height;
  const x=Math.max(0,Math.min(w-cw,w*preset.x-cw/2)),y=h*.94-ch;
  ctx.drawImage(char,x,y,cw,ch);
  return c.toDataURL("image/jpeg",.93);
}
async function refreshLayouts(){
  const run=++layoutRun,grid=$("layoutPresets"),preview=$("selectedLayoutPreview");
  selectedFrame="";layoutBusy=true;grid.replaceChildren();preview.hidden=true;
  const c=$("character").files[0],b=$("background").files[0];
  if(!c||!b){layoutBusy=false;$("layoutStatus").textContent="请先上传人物和背景。";return;}
  $("layoutStatus").textContent="正在本地生成构图预览…";
  try{
    const [bg,source]=await Promise.all([decodeFile(b),decodeFile(c)]);
    if(run!==layoutRun)return;
    const {image,warning}=prepareCharacter(source),[w,h]=frameSize();
    const frames=presets.map(p=>({p,uri:makeFrame(bg,image,p,w,h)}));
    const select=(entry)=>{
      selectedPreset=entry.p.id;selectedFrame=entry.uri;
      preview.src=entry.uri;preview.hidden=false;
      for(const el of grid.querySelectorAll("button"))el.setAttribute("aria-pressed",String(el.dataset.preset===selectedPreset));
      $("layoutStatus").textContent="已选择："+entry.p.label+" · "+w+"×"+h+(warning?"；"+warning:"");
    };
    for(const entry of frames){
      const button=document.createElement("button");button.type="button";button.dataset.preset=entry.p.id;button.setAttribute("aria-pressed","false");
      const img=document.createElement("img");img.src=entry.uri;img.alt=entry.p.label;
      const name=document.createElement("span");name.textContent=entry.p.label;
      button.append(img,name);button.onclick=()=>select(entry);grid.append(button);
    }
    select(frames.find(f=>f.p.id===selectedPreset)||frames[0]);
  }catch(e){if(run===layoutRun)$("layoutStatus").textContent=e.message||"构图生成失败";}
  finally{if(run===layoutRun)layoutBusy=false;}
}
let audioPreviewUrl="";
function previewSong(){
  const song=$("song").files[0]||songFromCover, player=$("mvAudioPreview");
  if(audioPreviewUrl)URL.revokeObjectURL(audioPreviewUrl);
  audioPreviewUrl="";
  $("audioStart").value="0";$("audioEnd").value="";
  $("audioStart").removeAttribute("max");$("audioEnd").removeAttribute("max");
  player.hidden=!song;
  if(song){audioPreviewUrl=URL.createObjectURL(song);player.src=audioPreviewUrl;}
  else{player.removeAttribute("src");player.load();}
  updateAudioSel();
}
$("mvAudioPreview").onloadedmetadata=()=>{
  const d=$("mvAudioPreview").duration;
  if(Number.isFinite(d)&&d>0){$("audioStart").max=d;$("audioEnd").max=d;$("audioEnd").placeholder=d.toFixed(2)+" 秒（歌曲末尾）";}
  updateAudioSel();
};
window.addEventListener("cahngge:cover-ready", event => {
  if (!(event.detail instanceof Blob)) return;
  songFromCover = event.detail;
  $("song").value = "";
  $("songInfo").textContent = "已自动带入主页面刚生成的翻唱音频。";previewSong();
});
$("song").onchange=()=>{songFromCover=null;$("songInfo").textContent=$("song").files[0]?.name || "请选择歌曲";previewSong();};
async function optimize() {
  const prompt = $("prompt").value;
  if (!prompt.trim()) throw new Error("请先填写原始描述");
  await ensureSaved();
  const result = await call("/optimize", {method:"POST", body:{prompt,model:$("textModel").value.trim()}, header:"X-Text-Key", key:$("textKey").value.trim(),apiBase:$("textBase").value.trim()});
  if ($("prompt").value !== prompt) throw new Error("原始描述已改变，请重新优化");
  $("prompt").value = result.prompt;
  return result.prompt;
}
$("optimize").onclick = async () => {
  $("optimize").disabled = true;
  try { status("正在优化描述…"); await optimize(); status("优化结果已填入唯一提示词框，请检查、编辑后再点击生成。"); }
  catch(e) { status(e.message); }
  finally { $("optimize").disabled = false; }
};
function currentGeneration() {
  if (layoutBusy || !selectedFrame || $("selectedLayoutPreview").hidden ||
      $("selectedLayoutPreview").getAttribute("src") !== selectedFrame)
    throw new Error("请先选择一张构图预设，确认完整首帧已显示");
  const prompt=$("prompt").value;
  if (!prompt.trim()) throw new Error("请填写视频描述");
  return {prompt,duration:Number($("duration").value)||4,ratio:$("ratio").value,resolution:$("resolution").value,
          layout_mode:"first_frame",images:[selectedFrame]};
}
function showH3Request(payload, snapshot, label) {
  const content=payload?.content;
  const sameImage=Array.isArray(content)&&content.length===3 &&
      content[0]?.type==="text" && content[0].text===snapshot.prompt &&
      content[1]?.type==="image_url" && content[1].role==="first_frame" &&
      content[2]?.type==="image_url" && content[2].role==="last_frame" &&
      content[1].image_url?.url===snapshot.images[0] &&
      content[2].image_url?.url===snapshot.images[0];
  if (!sameImage) {
    throw new Error("H3 请求核对失败：首帧/尾帧或提示词与页面提交内容不同");
  }
  $("h3Audit").hidden=false;
  $("h3AuditTitle").textContent=label;
  $("h3AuditImage").src=content[1].image_url.url;
  $("h3AuditPrompt").value=content[0].text;
  $("h3AuditParams").textContent=JSON.stringify({
    model:payload.model,duration:payload.duration,ratio:payload.ratio,
    resolution:payload.resolution,image_count:1,image_role:content[1].role
  },null,2);
}
$("inspectH3").onclick=async()=>{
  $("inspectH3").disabled=true;
  try {
    const snapshot=currentGeneration();
    const result=await call("/preview-request",{method:"POST",body:snapshot});
    showH3Request(result.request,snapshot,"本机待提交请求快照（未调用 H3、不扣费）");
    status("请求检查通过：仅1张首帧，提示词逐字一致。");
  } catch(e){status(e.message);}
  finally{$("inspectH3").disabled=false;}
};
async function poll(id, run, connection) {
  for (let i=0; i<240 && run===generation; i++) {
    const result = await call("/tasks/" + encodeURIComponent(id), connection);
    if (run!==generation) return;
    status("任务 " + id + " · " + result.status);
    if (result.ready) {
      const url = base + "/tasks/" + encodeURIComponent(id) + "/video";
      $("preview").src = url; $("preview").hidden = false;
      sourceReady = true;
      $("previewLoop").disabled=false;
      canRenderSource=result.publish_state === "new";
      $("render").disabled = !canRenderSource;
      if (result.mv_ready) showMV(id, result.publish_state === "new");
      if (result.publish_state !== "new") publishStatus(result.publish_state === "submitted" ? "此视频已经提交抖音" : "上次发布结果不明，请在抖音核查");
      return;
    }
    if (["failed","cancelled"].includes(result.status)) throw new Error("H3 " + result.status + ": " + JSON.stringify(result.error || ""));
    await pause(5000);
  }
  status("查询已暂停；可用任务 ID 继续查询，不会重新生成。");
}
// 批量生成：一次提交 N 个独立任务，全部完成后由用户挑选最佳。
async function pollOne(id, connection){
  for(let i=0;i<240;i++){
    const result=await call("/tasks/"+encodeURIComponent(id),connection);
    if(result.ready) return {ok:true,id,result};
    if(["failed","cancelled"].includes(result.status))
      return {ok:false,id,error:"H3 "+result.status+": "+JSON.stringify(result.error||"")};
    await pause(5000);
  }
  return {ok:false,id,error:"查询超时，可用任务 ID 继续查询"};
}
function renderCandidates(items){
  const grid=$("candidateGrid");
  grid.replaceChildren();
  items.forEach((item,index)=>{
    const card=document.createElement("div");
    card.className="candidate-card";
    const label=document.createElement("p");
    label.className="candidate-label";
    label.textContent="候选 "+(index+1);
    const video=document.createElement("video");
    video.controls=true; video.loop=true; video.muted=true; video.playsInline=true;
    video.src=base+"/tasks/"+encodeURIComponent(item.id)+"/video";
    const pick=document.createElement("button");
    pick.type="button"; pick.className="secondary";
    pick.textContent="选用这个";
    pick.onclick=()=>chooseCandidate(item.id,card);
    const idLine=document.createElement("p");
    idLine.className="muted candidate-id";
    idLine.textContent=item.id;
    card.append(label,video,pick,idLine);
    grid.append(card);
  });
  $("candidates").hidden=false;
}
function chooseCandidate(id,card){
  for(const el of $("candidateGrid").querySelectorAll(".candidate-card"))
    el.classList.toggle("selected",el===card);
  task=id; $("taskId").value=id;
  sessionStorage.setItem("cahngge.h3.task",id);
  $("preview").src=base+"/tasks/"+encodeURIComponent(id)+"/video";
  $("preview").hidden=false;
  sourceReady=true; canRenderSource=true;
  $("previewLoop").disabled=false; $("render").disabled=false;
  status("已选用候选任务 "+id+"，可在下方选择循环区间并合成。");
  $("preview").scrollIntoView({behavior:"smooth",block:"center"});
}

// 本地视频当循环素材：上传后拿到一个 local_ 开头的 id，之后和 H3 结果
// 走完全相同的 /tasks/{id}/... 链路，循环、变速、合成、发布都不用改。
function useLocalSource(data){
  resetPreview();
  task=data.task_id;
  $("taskId").value=task;
  $("preview").src=base+"/tasks/"+encodeURIComponent(task)+"/video";
  $("preview").hidden=false;
  sourceReady=true; canRenderSource=true;
  $("previewLoop").disabled=false; $("render").disabled=false;
  $("localSourceInfo").textContent="已载入 "+data.name+"（"+Number(data.duration).toFixed(2)+
    " 秒 · "+data.width+"×"+data.height+"）";
  status("已载入本地视频，可直接选择循环区间并合成。");
  $("preview").scrollIntoView({behavior:"smooth",block:"center"});
}
$("localVideo").onchange=async()=>{
  const input=$("localVideo");
  const file=input.files&&input.files[0];
  if(!file) return;
  if(busy||rendering) return status("正在处理其他任务，请稍后再选本地视频");
  $("localSourceInfo").textContent="正在上传 "+file.name+"（"+(file.size/1048576).toFixed(1)+" MB）…";
  try{
    const body=new FormData();
    body.append("video",file,file.name);
    const res=await fetch(base+"/sources",{method:"POST",body});
    const data=await res.json().catch(()=>null);
    if(!res.ok) throw new Error((data&&(data.detail||data.message))||("上传失败 HTTP "+res.status));
    useLocalSource(data);
  }catch(e){
    $("localSourceInfo").textContent="上传失败："+e.message;
    status("本地视频上传失败："+e.message);
  }finally{
    input.value="";
  }
};

$("generate").onclick = async () => {
  if (busy || rendering) return;
  let snapshot;
  try {snapshot=currentGeneration();} catch(e){return status(e.message);}
  const rawCount=Number($("batchCount").value);
  const count=Math.max(1,Math.min(5,Number.isFinite(rawCount)?Math.round(rawCount):1));
  $("batchCount").value=String(count);
  setBusy(true); resetPreview(); task=""; $("h3Audit").hidden=true;
  $("candidates").hidden=true; $("candidateGrid").replaceChildren();
  const run = ++generation;
  try {
    await ensureSaved();
    const connection = h3();
    if(JSON.stringify(currentGeneration())!==JSON.stringify(snapshot))
      throw new Error("构图或提示词已变化，请重新点击生成");
    // 逐个提交，避免瞬时并发触发上游限流；每个都是独立付费任务。
    const submitted=[];
    for(let i=1;i<=count;i++){
      status("正在提交第 "+i+"/"+count+" 个任务…");
      try{
        const result=await call("/generate",{method:"POST",...connection,body:snapshot});
        submitted.push(result.task_id);
        if(i===1) showH3Request(result.request,snapshot,"本次实际发送给配置的 H3 接口的请求（任务 "+result.task_id+"）");
      }catch(e){
        if(submitted.length===0) throw e;
        status("第 "+i+" 个提交失败："+e.message+"；已有 "+submitted.length+" 个任务在跑。");
        break;
      }
    }
    if(!submitted.length) throw new Error("没有成功提交任何任务");
    $("candidateStatus").textContent="已提交 "+submitted.length+" 个任务，等待生成完成…";
    $("candidates").hidden=false;
    const settled=[];
    for(const id of submitted){
      if(run!==generation) return;
      status("等待任务 "+id+" 完成…");
      const r=await pollOne(id,connection);
      if(r.ok) settled.push({id});
      else status("任务 "+id+" 失败："+r.error);
    }
    if(run!==generation) return;
    if(!settled.length) throw new Error("所有任务都未成功生成");
    renderCandidates(settled);
    if(settled.length===1){
      // 只生成一个时直接采用，不必再点一次。
      const only=settled[0].id;
      const card=$("candidateGrid").querySelector(".candidate-card");
      $("candidateStatus").textContent="已生成 1 个视频，可直接在下方选择循环区间。";
      chooseCandidate(only,card);
    }else{
      $("candidateStatus").textContent="共 "+settled.length+" 个可用候选，点击「选用这个」挑最好的一个。";
      status("生成完成："+settled.length+" 个候选待挑选。");
    }
  } catch(e) { status(e.message); }
  finally { setBusy(false); }
};
$("resume").onclick = async () => {
  if (busy || rendering) return;
  const id = $("taskId").value.trim();
  if (!id) return status("请输入任务 ID");
  setBusy(true); resetPreview(); task=id; const run=++generation;
  try { await ensureSaved(); sessionStorage.setItem("cahngge.h3.task",task); await poll(task,run,h3()); }
  catch(e) { status(e.message); }
  finally { setBusy(false); }
};
function selectedVideoRange(){
  const start=Number($("start").value), end=Number($("videoEnd").value);
  const duration=$("preview").duration;
  const max=Number.isFinite(duration)&&duration>0?Math.min(120,duration):120;
  const first=Math.floor(start*30+.5),last=Math.floor(end*30+.5);
  if($("start").value===""||$("videoEnd").value===""||
     !Number.isFinite(start)||!Number.isFinite(end)||start<0||end>max+.0001||
     end<=start||last-first<3||last>3600)
    throw new Error("请选择有效视频起止时间，至少约0.1秒且不能超过素材时长");
  return {start,end,mode:$("loopMode").value};
}
// 变速分段：每行 = 开始秒 / 结束秒 / 倍速，没被任何一行覆盖的部分保持原速。
// 0.5x 慢放一倍时长，2x 快放一半。倍速是真值，旁边的"时长"只是另一种填法。
function clampSpeed(v){
  const n=Number(v);
  if(!Number.isFinite(n)||n<=0) return 1;
  return Math.round(Math.max(0.25,Math.min(4,n))*1000)/1000;
}
function speedRows(){ return [...document.querySelectorAll("#speedRows .speed-row")]; }
function rowValues(row){
  const q=sel=>row.querySelector(sel);
  return {
    start:Number(q(".s-start").value),
    end:Number(q(".s-end").value),
    speed:clampSpeed(q(".s-rate").value),
  };
}
// 送后端的只包含真正变速、且落在所选片段内的段；缝隙由后端补成原速。
// 这里按帧量化并夹到所选区间内，和后端 resolve_speed_pieces 的口径一致。
function segmentsForServer(){
  let range;
  try{ range=selectedVideoRange(); }catch(e){ return []; }
  const first=Math.floor(range.start*30+.5), last=Math.floor(range.end*30+.5);
  const out=[];
  for(const row of speedRows()){
    const v=rowValues(row);
    if(!Number.isFinite(v.start)||!Number.isFinite(v.end)||v.end<=v.start) continue;
    if(Math.abs(v.speed-1)<0.001) continue;
    const a=Math.max(first,Math.floor(v.start*30+.5));
    const b=Math.min(last,Math.floor(v.end*30+.5));
    if(b-a<1) continue;
    out.push({start:a/30,end:b/30,speed:v.speed});
  }
  return out;
}
// 按 30fps 量化后拼出完整时间线，帧数与后端算法一致。
function timeline(){
  const {start,end,mode}=selectedVideoRange();
  const first=Math.floor(start*30+.5), last=Math.floor(end*30+.5);
  const spans=[];
  for(const row of speedRows()){
    const v=rowValues(row);
    if(!Number.isFinite(v.start)||!Number.isFinite(v.end)||v.end<=v.start) continue;
    const a=Math.max(first,Math.floor(v.start*30+.5));
    const b=Math.min(last,Math.floor(v.end*30+.5));
    if(b-a<1) continue;
    spans.push({a,b,s:v.speed});
  }
  spans.sort((x,y)=>x.a-y.a);
  for(let i=1;i<spans.length;i++)
    if(spans[i].a<spans[i-1].b) throw new Error("变速分段有重叠，请调整起止时间");
  const pieces=[]; let cursor=first;
  for(const s of spans){
    if(s.a>cursor) pieces.push({a:cursor,b:s.a,s:1});
    pieces.push(s); cursor=s.b;
  }
  if(cursor<last) pieces.push({a:cursor,b:last,s:1});
  let outFrames=0;
  for(const p of pieces) outFrames+=Math.max(1,Math.round((p.b-p.a)/p.s));
  const loopFrames=mode==="pingpong"?Math.max(1,2*outFrames-2):outFrames;
  return {start,end,mode,first,last,pieces,outFrames,loopFrames,
          baseFrames:last-first,changed:pieces.filter(p=>Math.abs(p.s-1)>0.001)};
}
function updateLoopInfo(){
  try{
    const t=timeline();
    const n=t.changed.length;
    const tail=t.mode==="pingpong"?" · 往返循环 "+(t.loopFrames/30).toFixed(2)+" 秒":"";
    $("loopInfo").textContent="截取 "+t.start.toFixed(2)+"–"+t.end.toFixed(2)+" 秒 · 原速 "+
      (t.baseFrames/30).toFixed(2)+" 秒 · 变速后 "+(t.outFrames/30).toFixed(2)+" 秒"+
      (n?"（"+n+" 段变速）":"")+tail;
    $("speedSummary").textContent=n
      ? t.changed.map(p=>(p.a/30).toFixed(2)+"–"+(p.b/30).toFixed(2)+" 秒 ×"+p.s.toFixed(2)+
          " → "+((Math.max(1,Math.round((p.b-p.a)/p.s)))/30).toFixed(2)+" 秒").join("；")
      : "未设置分段，全部原速";
  }catch(e){$("loopInfo").textContent=e.message;}
}
function bindSpeedRow(row){
  const q=sel=>row.querySelector(sel);
  const length=()=>{
    const a=Number(q(".s-start").value), b=Number(q(".s-end").value);
    return Number.isFinite(a)&&Number.isFinite(b)&&b>a?b-a:0;
  };
  const syncTarget=()=>{
    const len=length();
    if(len>0) q(".s-target").value=(len/clampSpeed(q(".s-rate").value)).toFixed(2);
  };
  const syncRate=()=>{
    const len=length(), t=Number(q(".s-target").value);
    if(len>0&&Number.isFinite(t)&&t>0)
      q(".s-rate").value=String(Math.round(clampSpeed(len/t)*100)/100);
  };
  q(".s-rate").addEventListener("input",()=>{syncTarget();updateLoopInfo();});
  q(".s-target").addEventListener("input",()=>{syncRate();updateLoopInfo();});
  for(const sel of [".s-start",".s-end"]) q(sel).addEventListener("input",()=>{syncTarget();updateLoopInfo();});
  q(".s-del").onclick=()=>{row.remove();updateLoopInfo();};
}
function addSpeedRow(start,end,speed){
  const row=document.createElement("div");
  row.className="speed-row";
  row.innerHTML='<label>开始<input class="s-start" type="number" min="0" max="15" step="0.01"></label>'+
    '<span class="dash">–</span>'+
    '<label>结束<input class="s-end" type="number" min="0" max="15" step="0.01"></label>'+
    '<label>倍速<input class="s-rate" type="number" min="0.25" max="4" step="0.05" value="1"></label>'+
    '<label>时长<input class="s-target" type="number" min="0.1" max="60" step="0.05"></label>'+
    '<button type="button" class="secondary s-del">删除</button>';
  $("speedRows").append(row);
  row.querySelector(".s-start").value=start.toFixed(2);
  row.querySelector(".s-end").value=end.toFixed(2);
  row.querySelector(".s-rate").value=String(Math.round(clampSpeed(speed)*100)/100);
  bindSpeedRow(row);
  row.querySelector(".s-target").value=(Math.max(0.01,end-start)/clampSpeed(speed)).toFixed(2);
  return row;
}
$("addSpeedRow").onclick=()=>{
  const rows=speedRows();
  const prev=rows.length?Number(rows[rows.length-1].querySelector(".s-end").value):NaN;
  const s=Number($("start").value)||0;
  const e=Number($("videoEnd").value)||s+1;
  let a=Number.isFinite(prev)?Math.min(prev,e-0.1):s;
  a=Math.max(s,Math.min(a,e-0.1));
  addSpeedRow(a,e,1);
  updateLoopInfo();
};
$("clearSpeedRows").onclick=()=>{$("speedRows").replaceChildren();updateLoopInfo();};
$("preview").onloadedmetadata=()=>{
  const max=Math.min(120,$("preview").duration);
  if(Number.isFinite(max)&&max>0){
    $("start").max=String(max);$("videoEnd").max=String(max);
    $("start").value="0";$("videoEnd").value=String(Math.floor(max*100)/100);
    updateLoopInfo();
  }
};
// 逐 0.01 秒 / 逐帧精确定位 H3 原始素材。
function updatePlayerTime(){
  const player=$("preview");
  const t=Number.isFinite(player.currentTime)?player.currentTime:0;
  $("playerTime").textContent=(Math.floor(t*100)/100).toFixed(2);
}
// 用整数刻度步进，避免浮点累积误差导致长按时卡住或跳步。
function seekBy(delta){
  const player=$("preview");
  if(!sourceReady||!Number.isFinite(player.duration))return;
  player.pause();
  const max=Number.isFinite(player.duration)?player.duration:15;
  const scale=100;                                  // 0.01 秒刻度
  const ticks=Math.round(player.currentTime*scale);
  const step=Math.round(delta*scale);
  const next=Math.max(0,Math.min(Math.round(max*scale),ticks+step));
  player.currentTime=next/scale;
  updatePlayerTime();
}
// 参考帧叠加：把某一帧固定成半透明图片盖在视频上，用来检查漂移/缩放。
function pinCurrentFrame(){
  const v=$("preview");
  if(!v.videoWidth || !Number.isFinite(v.duration)) return status("请先生成或恢复 H3 素材");
  try{
    const c=document.createElement("canvas");
    c.width=v.videoWidth; c.height=v.videoHeight;
    c.getContext("2d").drawImage(v,0,0);
    $("frameOverlay").src=c.toDataURL("image/png");
    $("frameOverlay").hidden=false;
    const t=(Math.floor(v.currentTime*100)/100).toFixed(2);
    status("已固定 "+t+"s 画面为参考帧，调透明度对比后续帧的漂移。");
  }catch(e){ status("固定参考帧失败："+e.message); }
}
$("pinFrame").onclick=pinCurrentFrame;
$("clearFrame").onclick=()=>{ $("frameOverlay").hidden=true; $("frameOverlay").removeAttribute("src"); };
$("overlayOpacity").oninput=()=>{
  const v=Number($("overlayOpacity").value);
  $("frameOverlay").style.opacity=String(Math.max(0,Math.min(100,v))/100);
  $("overlayOpacityValue").textContent=v+"%";
};
$("preview").addEventListener("timeupdate",updatePlayerTime);
$("preview").addEventListener("seeked",updatePlayerTime);
// 默认直接循环所选区间：播放时用 rAF 盯住结束点，到点立刻回跳开始点，
// 不用点服务器预览就能看接缝。暂停时不做限制，方便逐帧检查区间外画面。
let loopWatch=0;
function rangeBounds(){
  const v=$("preview");
  if(!Number.isFinite(v.duration)||v.duration<=0) return null;
  const a=Number($("start").value), b=Number($("videoEnd").value);
  const lo=Number.isFinite(a)&&a>=0?Math.min(a,v.duration):0;
  const hi=Number.isFinite(b)&&b>lo?Math.min(b,v.duration):v.duration;
  return {lo,hi};
}
function watchPreviewLoop(){
  cancelAnimationFrame(loopWatch);
  const tick=()=>{
    const v=$("preview");
    if(v.paused||v.ended){loopWatch=0;return;}
    const r=rangeBounds();
    if(r&&v.currentTime>=r.hi-0.005) v.currentTime=r.lo;
    loopWatch=requestAnimationFrame(tick);
  };
  loopWatch=requestAnimationFrame(tick);
}
$("preview").addEventListener("play",watchPreviewLoop);
$("preview").addEventListener("ended",()=>{
  const r=rangeBounds();
  if(!r) return;
  $("preview").currentTime=r.lo;
  $("preview").play().catch(()=>{});
});
// 歌曲选段：试听时从开始时间播到结束时间，循环；到点立刻回跳。
function audioBounds(){
  const a=$("mvAudioPreview");
  const total=Number.isFinite(a.duration)?a.duration:0;
  if(!total) return null;
  const lo=Math.max(0,Math.min(total,Number($("audioStart").value)||0));
  const raw=$("audioEnd").value.trim();
  const hi=raw===""?total:Math.max(lo,Math.min(total,Number(raw)||0));
  return {lo,hi:Math.max(lo,hi)};
}
function updateAudioSel(){
  const b=audioBounds();
  $("audioSel").textContent=b?b.lo.toFixed(2)+"–"+b.hi.toFixed(2)+"（"+(b.hi-b.lo).toFixed(2)+" 秒）":"0.00–0.00";
}
let audioWatch=0;
function stopAudioWatch(){
  cancelAnimationFrame(audioWatch);audioWatch=0;
  $("audioPlay").textContent="试听选段";
}
function watchAudio(){
  const a=$("mvAudioPreview");
  const tick=()=>{
    const b=audioBounds();
    if(a.paused||!b){audioWatch=0;$("audioPlay").textContent="试听选段";return;}
    if(a.currentTime>=b.hi-0.02||a.currentTime<b.lo-0.05) a.currentTime=b.lo;
    audioWatch=requestAnimationFrame(tick);
  };
  audioWatch=requestAnimationFrame(tick);
}
$("audioPlay").onclick=()=>{
  const a=$("mvAudioPreview"), b=audioBounds();
  if(!b) return;
  if(!a.paused){a.pause();stopAudioWatch();return;}
  a.currentTime=b.lo;
  a.play().then(()=>{$("audioPlay").textContent="停止试听";watchAudio();}).catch(e=>{$("songInfo").textContent="无法播放："+e.message;});
};
for(const [button,field] of [["markAudioStart","audioStart"],["markAudioEnd","audioEnd"]]){
  $(button).onclick=()=>{
    const a=$("mvAudioPreview");
    if(!Number.isFinite(a.duration)) return;
    $(field).value=(Math.floor(a.currentTime*100)/100).toFixed(2);
    updateAudioSel();
  };
}
$("audioFull").onclick=()=>{$("audioStart").value="0";$("audioEnd").value="";updateAudioSel();};
for(const id of ["audioStart","audioEnd"]) $(id).addEventListener("input",updateAudioSel);
$("mvAudioPreview").addEventListener("timeupdate",()=>{
  const a=$("mvAudioPreview");
  if(!Number.isFinite(a.duration)) return;
  $("songInfo").textContent="正在试听 "+a.currentTime.toFixed(2)+" / "+a.duration.toFixed(2)+" 秒";
});
$("mvAudioPreview").addEventListener("pause",stopAudioWatch);
// 点按走一步，长按持续连发（先慢后快），松开/移出即停。
function bindRepeat(button, delta){
  const el=$(button);
  let timer=null, holdTimer=null;
  const stop=()=>{
    if(holdTimer){clearTimeout(holdTimer);holdTimer=null;}
    if(timer){clearInterval(timer);timer=null;}
  };
  const fire=()=>seekBy(delta);
  el.addEventListener("pointerdown",e=>{
    e.preventDefault();
    fire();
    holdTimer=setTimeout(()=>{          // 450ms 后进入连发
      timer=setInterval(fire,60);        // 约 16 步/秒
    },450);
  });
  for(const ev of ["pointerup","pointercancel","pointerleave"]) el.addEventListener(ev,stop);
  el.addEventListener("click",e=>e.preventDefault());
  el.addEventListener("contextmenu",e=>e.preventDefault());
}
bindRepeat("seekBack",-0.01);
bindRepeat("seekFwd",0.01);
bindRepeat("frameBack",-1/30);
bindRepeat("frameFwd",1/30);
for(const id of ["start","videoEnd","loopMode"]) $(id).addEventListener("input",updateLoopInfo);
for(const [button,field] of [["markVideoStart","start"],["markVideoEnd","videoEnd"]]){
  $(button).onclick=()=>{
    const player=$("preview");
    if(!sourceReady||!Number.isFinite(player.duration))return;
    const time=Math.min(15,player.duration,player.currentTime);
    $(field).value=(Math.floor(time*100)/100).toFixed(2);updatePlayerTime();updateLoopInfo();
  };
}
function loopForm(range){
  const body=new FormData();
  body.append("start",String(range.start));body.append("video_end",String(range.end));
  body.append("loop_mode",range.mode);body.append("full_bleed",String($("fullBleed").checked));
  body.append("segments",JSON.stringify(segmentsForServer()));
  return body;
}
$("previewLoop").onclick=async()=>{
  if(!sourceReady||!task||rendering||busy)return;
  let range;
  try{range=selectedVideoRange();timeline();}catch(e){return $("renderStatus").textContent=e.message;}
  rendering=true;$("previewLoop").disabled=true;
  $("render").disabled=true;$("generate").disabled=true;$("resume").disabled=true;
  const id=task,wasPublishDisabled=$("publish").disabled;
  $("publish").disabled=true;
  try{
    $("renderStatus").textContent="本地制作循环预览，不调用 H3…";
    const res=await fetch(base+"/tasks/"+encodeURIComponent(id)+"/preview-loop",{method:"POST",body:loopForm(range)});
    const result=await parseResponse(res,"循环预览");
    $("loopPreview").src=base+"/tasks/"+encodeURIComponent(id)+"/loop-preview?v="+Date.now();
    $("loopPreview").hidden=false;
    $("loopPreview").play().catch(()=>{});
    $("renderStatus").textContent="循环预览完成："+result.loop_duration.toFixed(2)+" 秒。尚未更改已合成的 MV。";
  }catch(e){$("renderStatus").textContent=e.message;}
  finally{
    rendering=false;$("previewLoop").disabled=false;$("render").disabled=!sourceReady||!canRenderSource;
    $("generate").disabled=false;$("resume").disabled=false;$("publish").disabled=wasPublishDisabled;
  }
};
function showMV(id, canPublish) {
  const path=base+"/tasks/"+encodeURIComponent(id);
  const stamp="?v="+Date.now();
  $("loopPreview").src=path+"/loop"+stamp; $("loopPreview").hidden=false;
  $("mvPreview").src=path+"/mv"+stamp; $("mvPreview").hidden=false;
  $("download").href=path+"/mv"; $("download").download=id+"-MV.mp4"; $("download").hidden=false;
  ready=true; $("publish").disabled=!canPublish;
}
$("render").onclick = async () => {
  if (!sourceReady || !canRenderSource || !task || rendering || busy) return;
  const song=$("song").files[0] || songFromCover;
  if (!song) return $("renderStatus").textContent="请选择完整翻唱音频";
  let range;
  try{range=selectedVideoRange();timeline();}catch(e){return $("renderStatus").textContent=e.message;}
  const audioStart=Number($("audioStart").value||0),audioEnd=$("audioEnd").value.trim();
  const total=$("mvAudioPreview").duration;
  if (!Number.isFinite(audioStart)||audioStart<0||(audioEnd!==""&&(!Number.isFinite(Number(audioEnd))||Number(audioEnd)<=audioStart))||(Number.isFinite(total)&&(audioStart>=total||(audioEnd!==""&&Number(audioEnd)>total+0.1)))) return $("renderStatus").textContent="请输入有效的音频起止时间";
  rendering=true; $("render").disabled=true; $("previewLoop").disabled=true; $("generate").disabled=true; $("resume").disabled=true; $("publish").disabled=true;
  const body=loopForm(range);body.append("audio",song,song.name||"cover.audio");body.append("audio_start",String(audioStart));if(audioEnd!=="")body.append("audio_end",audioEnd);
  try {
    $("renderStatus").textContent="本机正在循环拼接并合成歌曲…";
    const res=await fetch(base+"/tasks/"+encodeURIComponent(task)+"/render",{method:"POST",body});
    const data=await parseResponse(res,"MV 合成");
    showMV(task,true);
    $("renderStatus").textContent="已合成："+data.loop_duration.toFixed(2)+"秒循环 × 所选音频，"+data.audio_start.toFixed(2)+"–"+data.audio_end.toFixed(2)+" 秒，成品约 "+data.duration.toFixed(2)+" 秒。";
  } catch(e) { $("renderStatus").textContent=e.message+"；可调整视频起止时间并重试，不会再次调用 H3。"; }
  finally { rendering=false; $("render").disabled=!canRenderSource; $("previewLoop").disabled=!sourceReady; $("generate").disabled=false; $("resume").disabled=false; }
};
$("publish").onclick = async () => {
  if (!ready || !task) return;
  const tags = $("tags").value.trim().split(/\s+/).filter(Boolean).map(t=>t.startsWith("#")?t:"#"+t);
  const text = [$("caption").value.trim(),...tags].filter(Boolean).join(" ");
  const open_id = $("openId").value.trim();
  if (!text || text.length>1000 || !open_id) return publishStatus("请填写作品描述（合计不超过1000字）及 Open ID。");
  const private_status = Number($("visibility").value);
  $("publish").disabled = true; $("render").disabled = true; $("generate").disabled = true; $("resume").disabled = true;
  try {
    await ensureSaved();
    if ($("openId").value.trim()!==open_id) throw new Error("抖音账号已改变，请重新确认发布账号");
    publishStatus("正在上传并创建作品，请勿重复提交…");
    const result = await call("/tasks/"+encodeURIComponent(task)+"/publish",{method:"POST",header:"X-Douyin-Token",key:"",body:{text,open_id,private_status,allow_download:$("allowDownload").checked}});
    publishStatus("抖音已接收作品，等待平台审核。作品 ID："+result.item_id);
  } catch(e) {
    publishStatus(e.message + "；请先查询任务状态或检查抖音作品，再决定是否重试。");
  } finally { $("generate").disabled=false; $("resume").disabled=false; }
};
$("taskId").value = "";  // 不自动回填：每次点生成都创建全新任务，可反复重做挑最好


})();
