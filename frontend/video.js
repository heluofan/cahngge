"use strict";
const $ = id => document.getElementById(id);
let task = "", ready = false, generation = 0, busy = false;
let songFromCover = null, sourceReady = false, rendering = false;
const base = "/local/video";
async function call(path, {method="GET", body, header, key} = {}) {
  const headers = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (header && key) headers[header] = key;
  const response = await fetch(base + path, {method, headers, body: body === undefined ? undefined : JSON.stringify(body)});
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail || data));
  return data;
}
const status = message => { $("status").textContent = message; };
const publishStatus = message => { $("publishStatus").textContent = message; };
const h3 = () => ({header:"X-H3-Key", key:$("h3key").value});
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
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
for (const id of ["character","background"]) {
  let url;
  $(id).onchange = () => {
    if (url) URL.revokeObjectURL(url);
    const file = $(id).files[0], img = $(id+"Preview");
    img.hidden = !file;
    if (file) { url = URL.createObjectURL(file); img.src = url; }
  };
}
function openCoverDB() {
  return new Promise((resolve,reject)=>{
    const request = indexedDB.open("cahngge-cover-transfer",1);
    request.onupgradeneeded = ()=>request.result.createObjectStore("audio");
    request.onsuccess=()=>resolve(request.result);
    request.onerror=()=>reject(request.error);
  });
}
async function restoreCover() {
  if (new URLSearchParams(location.search).get("cover")!=="1") return;
  const db = await openCoverDB();
  try {
    const blob = await new Promise((resolve,reject)=>{
      const tx=db.transaction("audio","readwrite"), store=tx.objectStore("audio"), req=store.get("latest");
      let value; req.onsuccess=()=>{value=req.result;store.delete("latest");};
      tx.oncomplete=()=>resolve(value);tx.onerror=()=>reject(tx.error);
    });
    if (blob instanceof Blob) {
      songFromCover=blob;
      $("songInfo").textContent="已带入刚刚生成的翻唱音频。";
    }
  } finally { db.close(); }
}
$("song").onchange=()=>{songFromCover=null;$("songInfo").textContent=$("song").files[0]?.name || "请选择歌曲";};
restoreCover().catch(e=>$("songInfo").textContent="无法带入音频，请手动上传翻唱成品。");
async function optimize() {
  const prompt = $("prompt").value;
  if (!prompt.trim()) throw new Error("请先填写原始描述");
  const result = await call("/optimize", {method:"POST", body:{prompt}, header:"X-Text-Key", key:$("textKey").value});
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
async function poll(id, run) {
  for (let i=0; i<240 && run===generation; i++) {
    const result = await call("/tasks/" + encodeURIComponent(id), h3());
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
    let prompt = raw;
    if ($("useOptimize").checked) prompt = $("optimized").value.trim() || await optimize();
    status("正在提交 MiniMax-H3…");
    const result = await call("/generate",{method:"POST",...h3(),body:{prompt,duration,ratio:$("ratio").value,resolution:$("resolution").value,generate_audio:false,position:$("position").value,images:await Promise.all(files.map(readImage))}});
    task = result.task_id; $("taskId").value = task;
    sessionStorage.setItem("cahngge.h3.task",task);
    await poll(task,run);
  } catch(e) { status(e.message + (task ? "；可查询已有任务。" : "")); }
  finally { setBusy(false); }
};
$("resume").onclick = async () => {
  if (busy || rendering) return;
  const id = $("taskId").value.trim();
  if (!id) return status("请输入任务 ID");
  setBusy(true); resetPreview(); task=id; const run=++generation;
  try { sessionStorage.setItem("cahngge.h3.task",task); await poll(task,run); }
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
  const body=new FormData();body.append("audio",song,song.name||"cover.audio");body.append("start",String(start));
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
    publishStatus("正在上传并创建作品，请勿重复提交…");
    const result = await call("/tasks/"+encodeURIComponent(task)+"/publish",{method:"POST",header:"X-Douyin-Token",key:$("douyinToken").value,body:{text,open_id,private_status,allow_download:$("allowDownload").checked}});
    publishStatus("抖音已接收作品，等待平台审核。作品 ID："+result.item_id);
  } catch(e) {
    publishStatus(e.message + "；请先查询任务状态或检查抖音作品，再决定是否重试。");
  } finally { $("generate").disabled=false; $("resume").disabled=false; }
};
$("taskId").value = sessionStorage.getItem("cahngge.h3.task") || "";
call("/config").then(c=>{$("textModel").value=c.text_model;}).catch(e=>status(e.message));
