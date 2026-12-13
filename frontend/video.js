"use strict";
const $ = id => document.getElementById(id);
let task = "", ready = false, generation = 0, busy = false;
let thumbs = [];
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
  ready = false;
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
$("images").onchange = () => {
  thumbs.forEach(URL.revokeObjectURL);
  thumbs = [];
  $("thumbs").replaceChildren();
  for (const file of Array.from($("images").files).slice(0,9)) {
    const url = URL.createObjectURL(file);
    thumbs.push(url);
    const img = document.createElement("img");
    img.src = url;
    img.alt = file.name;
    $("thumbs").append(img);
  }
};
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
      $("download").href = url; $("download").download = id + ".mp4"; $("download").hidden = false;
      ready = true;
      $("publish").disabled = result.publish_state !== "new";
      if (result.publish_state !== "new") publishStatus(result.publish_state === "submitted" ? "此视频已经提交抖音" : "上次发布结果不明，请在抖音核查");
      return;
    }
    if (["failed","cancelled"].includes(result.status)) throw new Error("H3 " + result.status + ": " + JSON.stringify(result.error || ""));
    await pause(5000);
  }
  status("查询已暂停；可用任务 ID 继续查询，不会重新生成。");
}
$("generate").onclick = async () => {
  if (busy) return;
  const files = Array.from($("images").files);
  const duration = Number($("duration").value);
  if (!Number.isInteger(duration) || duration<4 || duration>15) return status("时长必须是 4–15 秒的整数");
  if (!files.length || files.length>9) return status("请选择 1–9 张参考图");
  if (files.some(f=>!["image/jpeg","image/png","image/webp"].includes(f.type) || f.size>30*1024*1024) || files.reduce((sum,f)=>sum+f.size,0)>46*1024*1024) return status("图片格式或大小超限");
  const raw = $("prompt").value;
  if (!raw.trim()) return status("请填写视频描述");
  setBusy(true); resetPreview(); const run = ++generation;
  try {
    let prompt = raw;
    if ($("useOptimize").checked) prompt = $("optimized").value.trim() || await optimize();
    status("正在提交 MiniMax-H3…");
    const result = await call("/generate",{method:"POST",...h3(),body:{prompt,duration,ratio:$("ratio").value,resolution:$("resolution").value,generate_audio:$("audio").checked,images:await Promise.all(files.map(readImage))}});
    task = result.task_id; $("taskId").value = task;
    sessionStorage.setItem("cahngge.h3.task",task);
    await poll(task,run);
  } catch(e) { status(e.message + (task ? "；可查询已有任务。" : "")); }
  finally { setBusy(false); }
};
$("resume").onclick = async () => {
  if (busy) return;
  const id = $("taskId").value.trim();
  if (!id) return status("请输入任务 ID");
  setBusy(true); resetPreview(); task=id; const run=++generation;
  try { sessionStorage.setItem("cahngge.h3.task",task); await poll(task,run); }
  catch(e) { status(e.message); }
  finally { setBusy(false); }
};
$("publish").onclick = async () => {
  if (!ready || !task) return;
  const tags = $("tags").value.trim().split(/\s+/).filter(Boolean).map(t=>t.startsWith("#")?t:"#"+t);
  const text = [$("caption").value.trim(),...tags].filter(Boolean).join(" ");
  const open_id = $("openId").value.trim();
  if (!text || text.length>1000 || !open_id) return publishStatus("请填写作品描述（合计不超过1000字）及 Open ID。");
  const private_status = Number($("visibility").value);
  $("publish").disabled = true; $("generate").disabled = true; $("resume").disabled = true;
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
