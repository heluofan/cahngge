(()=>{
"use strict";
const $ = id => document.getElementById(id);
let task = "", ready = false, generation = 0, busy = false;
let songFromCover = null, sourceReady = false, rendering = false;
const base = "/local/video";
async function call(path, {method="GET", body, header, key, apiBase} = {}) {
  const headers = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (header && key) headers[header] = key;
  if (apiBase) headers[header === "X-H3-Key" ? "X-H3-Base" : "X-Text-Base"] = apiBase;
  const response = await fetch(base + path, {method, headers, body: body === undefined ? undefined : JSON.stringify(body)});
  const contentType = response.headers.get("content-type") || "";
  if (!contentType.includes("application/json")) {
    const text = await response.text();
    throw new Error(`本机服务返回了非 JSON 响应（HTTP ${response.status}）：${text.slice(0, 200) || "空响应"}。请查看本机控制台日志。`);
  }
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail || data));
  return data;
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
  ready = false; sourceReady = false; $("render").disabled = true;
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
$("useOptimize").onchange = () => { $("optPanel").hidden = !$("useOptimize").checked; };
$("prompt").oninput = () => { $("optimized").value = ""; };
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
let layoutRun=0, selectedPreset="midleft-small", selectedFrame="", selectedLayer=null, selectedMatte="", layoutBusy=false;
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
function makeMatte(char){
  const p=char.getContext("2d").getImageData(0,0,char.width,char.height).data;
  const colors=[{name:"green",css:"#00ff00",count:0},{name:"magenta",css:"#ff00ff",count:0},{name:"blue",css:"#0000ff",count:0}];
  for(let i=0;i<p.length;i+=4)if(p[i+3]>128){
    const r=p[i],g=p[i+1],b=p[i+2];
    if(g-Math.max(r,b)>30)colors[0].count++;
    if(Math.min(r,b)-g>30)colors[1].count++;
    if(b-Math.max(r,g)>30)colors[2].count++;
  }
  colors.sort((a,b)=>a.count-b.count);
  const key=colors[0],c=canvasOf(768,768),ctx=c.getContext("2d",{alpha:false});
  ctx.fillStyle=key.css;ctx.fillRect(0,0,768,768);
  const z=Math.min(540/char.height,540/char.width),w=char.width*z,h=char.height*z;
  ctx.drawImage(char,(768-w)/2,(768-h)/2,w,h);
  return {uri:c.toDataURL("image/png"),key:key.name};
}
function makeFrame(bg,char,preset,w,h){
  const c=canvasOf(w,h),ctx=c.getContext("2d",{alpha:false});
  // Fill canvas by center cover, including source transparency.
  const z=Math.max(w/bg.width,h/bg.height);
  ctx.fillStyle="#202020";ctx.fillRect(0,0,w,h);
  ctx.drawImage(bg,(w-bg.width*z)/2,(h-bg.height*z)/2,bg.width*z,bg.height*z);
  const ch=Math.min(h*preset.h,w*.85*char.height/char.width),cw=ch*char.width/char.height;
  const x=Math.max(0,Math.min(w-cw,w*preset.x-cw/2)),y=h*.94-ch;
  const background=c.toDataURL("image/png");
  ctx.drawImage(char,x,y,cw,ch);
  return {uri:c.toDataURL("image/jpeg",.93),layer:{background,x:(x+cw/2)/w,bottom:(y+ch)/h,height:ch/h,width:cw/w}};
}
async function refreshLayouts(){
  const run=++layoutRun,grid=$("layoutPresets"),preview=$("selectedLayoutPreview");
  selectedFrame="";selectedLayer=null;selectedMatte="";layoutBusy=true;grid.replaceChildren();preview.hidden=true;
  const c=$("character").files[0],b=$("background").files[0];
  if(!c||!b){layoutBusy=false;$("layoutStatus").textContent="请先上传人物和背景。";return;}
  $("layoutStatus").textContent="正在本地生成构图预览…";
  try{
    const [bg,source]=await Promise.all([decodeFile(b),decodeFile(c)]);
    if(run!==layoutRun)return;
    const {image,warning}=prepareCharacter(source),[w,h]=frameSize();
    if(warning.startsWith("人物图未检测"))throw new Error("锁定构图需要透明人物图或可去除的纯色背景，请更换素材。");
    const matte=makeMatte(image);
    const frames=presets.map(p=>({p,...makeFrame(bg,image,p,w,h)}));
    const select=(entry)=>{
      selectedPreset=entry.p.id;selectedFrame=entry.uri;selectedMatte=matte.uri;
      selectedLayer={...entry.layer,key_color:matte.key,preview:entry.uri};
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
}
$("mvAudioPreview").onloadedmetadata=()=>{
  const d=$("mvAudioPreview").duration;
  if(Number.isFinite(d)&&d>0){$("audioStart").max=d;$("audioEnd").max=d;$("audioEnd").placeholder=d.toFixed(2)+" 秒（歌曲末尾）";}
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
  $("optimized").value = result.prompt;
  return result.prompt;
}
$("optimize").onclick = async () => {
  $("optimize").disabled = true;
  try { status("正在优化描述…"); await optimize(); status("描述已优化，可直接编辑。"); }
  catch(e) { status(e.message); }
  finally { $("optimize").disabled = false; }
};
function readImage(file) {
  return new Promise((resolve,reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("无法读取图片"));
    reader.readAsDataURL(file);
  });
}
async function poll(id, run, connection) {
  $("rawVideoLink").href=base+"/tasks/"+encodeURIComponent(id)+"/raw";
  $("rawVideoLink").hidden=false;
  for (let i=0; i<240 && run===generation; i++) {
    const result = await call("/tasks/" + encodeURIComponent(id), connection);
    if (run!==generation) return;
    const report=result.layout_report||{};
    status("任务 " + id + " · " + result.status + (report.salvaged ? "；已用连续有效片段制作循环（有效 "+report.valid_frames+"/"+report.total_frames+" 帧，最长连续 "+report.longest_valid_run+" 帧）" : ""));
    if (result.ready) {
      const url = base + "/tasks/" + encodeURIComponent(id) + "/video";
      $("preview").src = url; $("preview").hidden = false;
      sourceReady = true;
      $("render").disabled = result.publish_state !== "new";
      if (result.mv_ready) showMV(id, result.publish_state === "new");
      if (result.publish_state !== "new") publishStatus(result.publish_state === "submitted" ? "此视频已经提交抖音" : "上次发布结果不明，请在抖音核查");
      return;
    }
    if (["failed","cancelled"].includes(result.status)) throw new Error("H3 " + result.status + ": " + JSON.stringify(result.error || ""));
    await pause(5000);
  }
  status("查询已暂停；可用任务 ID 继续查询，不会重新生成。");
}
$("generate").onclick = async () => {
  if (busy || rendering) return;
  const files = [$("character").files[0], $("background").files[0]];
  const duration = 4;
  if (files.some(f=>!f)) return status("请分别上传动漫人物和背景两张参考图");
  if (files.some(f=>!["image/jpeg","image/png","image/webp"].includes(f.type) || f.size>30*1024*1024) || files.reduce((sum,f)=>sum+f.size,0)>46*1024*1024) return status("图片格式或大小超限");
  if (layoutBusy || !selectedFrame || !selectedLayer) return status("请先选择一张构图预设");
  const frame=selectedMatte, layer=selectedLayer, ratio=$("ratio").value;
  const raw = $("prompt").value;
  if (!raw.trim()) return status("请填写视频描述");
  setBusy(true); resetPreview(); $("rawVideoLink").hidden=true; task=""; const run = ++generation;
  try {
    await ensureSaved();
    const connection = h3();
    let prompt = raw;
    if ($("useOptimize").checked) prompt = $("optimized").value.trim() || await optimize();
    status("正在提交人物独立动画到 MiniMax-H3，原背景由本地锁定…");
    const result = await call("/generate",{method:"POST",...connection,body:{prompt,duration,ratio,resolution:$("resolution").value,layout_mode:"character_layer",images:[frame],layer}});
    task = result.task_id; $("taskId").value = task;
    sessionStorage.setItem("cahngge.h3.task",task);
    await poll(task,run,connection);
  } catch(e) { status(e.message + (task ? "；可查询已有任务。" : "")); }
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
function showMV(id, canPublish) {
  const path=base+"/tasks/"+encodeURIComponent(id);
  const stamp="?v="+Date.now();
  $("loopPreview").src=path+"/loop"+stamp; $("loopPreview").hidden=false;
  $("mvPreview").src=path+"/mv"+stamp; $("mvPreview").hidden=false;
  $("download").href=path+"/mv"; $("download").download=id+"-MV.mp4"; $("download").hidden=false;
  ready=true; $("publish").disabled=!canPublish;
}
$("render").onclick = async () => {
  if (!sourceReady || !task || rendering) return;
  const song=$("song").files[0] || songFromCover;
  if (!song) return $("renderStatus").textContent="请选择完整翻唱音频";
  const start=Number($("start").value);
  if (!Number.isFinite(start)||start<0||start>2.5) return $("renderStatus").textContent="截取起点须为0–2.5秒";
  const audioStart=Number($("audioStart").value||0),audioEnd=$("audioEnd").value.trim();
  const total=$("mvAudioPreview").duration;
  if (!Number.isFinite(audioStart)||audioStart<0||(audioEnd!==""&&(!Number.isFinite(Number(audioEnd))||Number(audioEnd)<=audioStart))||(Number.isFinite(total)&&(audioStart>=total||(audioEnd!==""&&Number(audioEnd)>total+0.1)))) return $("renderStatus").textContent="请输入有效的音频起止时间";
  rendering=true; $("render").disabled=true; $("generate").disabled=true; $("resume").disabled=true; $("publish").disabled=true;
  const body=new FormData();body.append("audio",song,song.name||"cover.audio");body.append("start",String(start));body.append("full_bleed",String($("fullBleed").checked));body.append("audio_start",String(audioStart));if(audioEnd!=="")body.append("audio_end",audioEnd);
  try {
    $("renderStatus").textContent="本机正在循环拼接并合成歌曲…";
    const res=await fetch(base+"/tasks/"+encodeURIComponent(task)+"/render",{method:"POST",body});
    const data=await res.json();
    if (!res.ok) throw new Error(typeof data.detail==="string"?data.detail:JSON.stringify(data.detail));
    showMV(task,true);
    $("renderStatus").textContent="已合成：2秒循环 × 所选音频，"+data.audio_start.toFixed(2)+"–"+data.audio_end.toFixed(2)+" 秒，成品约 "+data.duration.toFixed(2)+" 秒。";
  } catch(e) { $("renderStatus").textContent=e.message+"；可调整起点并重试，不会再次调用 H3。"; }
  finally { rendering=false; $("render").disabled=false; $("generate").disabled=false; $("resume").disabled=false; }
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
$("taskId").value = sessionStorage.getItem("cahngge.h3.task") || "";


})();
