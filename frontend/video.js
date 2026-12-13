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
$("ratio").addEventListener("change",()=>{$("fullBleed").checked=$("ratio").value==="16:9";});
for (const id of ["character","background"]) {
  let url;
  $(id).onchange = () => {
    if (url) URL.revokeObjectURL(url);
    const file = $(id).files[0], img = $(id+"Preview");
    img.hidden = !file;
    if (file) { url = URL.createObjectURL(file); img.src = url; }
  };
}
window.addEventListener("cahngge:cover-ready", event => {
  if (!(event.detail instanceof Blob)) return;
  songFromCover = event.detail;
  $("song").value = "";
  $("songInfo").textContent = "已自动带入主页面刚生成的翻唱音频。";
});
$("song").onchange=()=>{songFromCover=null;$("songInfo").textContent=$("song").files[0]?.name || "请选择歌曲";};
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
  for (let i=0; i<240 && run===generation; i++) {
    const result = await call("/tasks/" + encodeURIComponent(id), connection);
    if (run!==generation) return;
    status("任务 " + id + " · " + result.status);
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
  const raw = $("prompt").value;
  if (!raw.trim()) return status("请填写视频描述");
  setBusy(true); resetPreview(); const run = ++generation;
  try {
    await ensureSaved();
    const connection = h3();
    let prompt = raw;
    if ($("useOptimize").checked) prompt = $("optimized").value.trim() || await optimize();
    status("正在提交 MiniMax-H3…");
    const result = await call("/generate",{method:"POST",...connection,body:{prompt,duration,ratio:$("ratio").value,resolution:$("resolution").value,images:await Promise.all(files.map(readImage))}});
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
  rendering=true; $("render").disabled=true; $("generate").disabled=true; $("resume").disabled=true; $("publish").disabled=true;
  const body=new FormData();body.append("audio",song,song.name||"cover.audio");body.append("start",String(start));body.append("full_bleed",String($("fullBleed").checked));
  try {
    $("renderStatus").textContent="本机正在循环拼接并合成歌曲…";
    const res=await fetch(base+"/tasks/"+encodeURIComponent(task)+"/render",{method:"POST",body});
    const data=await res.json();
    if (!res.ok) throw new Error(typeof data.detail==="string"?data.detail:JSON.stringify(data.detail));
    showMV(task,true);
    $("renderStatus").textContent="已合成：2秒循环 × 完整歌曲，音频约 "+data.duration+" 秒。";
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
