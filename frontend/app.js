const $ = (id) => document.getElementById(id);
let sourceFile = null;
let referenceFile = null;
let activeJobId = null;
let sourcePreviewUrl = null;
let referencePreviewUrl = null;
let pollTimer = null;
let profileReady = false;
let profileEngine = null;

function formatBytes(bytes) {
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(0) + " KB";
  return (bytes / 1024 / 1024).toFixed(1) + " MB";
}
function setMessage(node, message, isError) {
  node.textContent = message || "";
  node.classList.toggle("error", Boolean(isError));
}
function resetConvertButton() {
  $("convertBtn").innerHTML = "<span>♫</span> 开始生成翻唱 <span class='button-arrow'>→</span>";
}
function setHealth(ready, message) {
  $("healthDot").parentElement.classList.toggle("ready", Boolean(ready));
  $("healthText").textContent = message;
}
async function refreshHealth() {
  try {
    const response = await fetch("/api/health");
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "服务不可用");
    const hasRuntime = Boolean(data.seedvc_installed || data.rvc_installed);
    if (!hasRuntime) {
      setHealth(false, "请先安装推理引擎");
    } else if (!data.ffmpeg || !data.ffprobe) {
      setHealth(false, "缺少 FFmpeg");
    } else if (!data.cuda_available) {
      setHealth(false, "CPU 模式 · 推理较慢");
    } else if (data.profile_engine === "rvc") {
      setHealth(true, "若叶睦 RVC GPU 已就绪");
    } else {
      setHealth(true, "GPU 推理引擎已就绪");
    }
  } catch (error) {
    setHealth(false, "无法连接后端");
  }
}
async function refreshProfile() {
  try {
    const response = await fetch("/api/profiles");
    const data = await response.json();
    const profile = (data.profiles || []).find((item) => item.id === "wakaba-mutsumi");
    profileReady = Boolean(profile && profile.ready);
    profileEngine = profile ? profile.engine : null;
    $("profileBadge").classList.toggle("ready", profileReady);
    $("profileBadge").classList.toggle("pending", !profileReady);
    if (profileEngine === "rvc") {
      $("profileBadge").innerHTML = "<i></i> 若叶睦 RVC 模型已就绪";
      $("profileInstructionsText").textContent = "专属 RVC 模型已安装。现在只需上传歌曲即可直接转换，无需再上传参考音频。";
      $("referenceSetup").classList.add("hidden");
      $("stepsSetting").classList.add("hidden");
      $("settingsGrid").classList.add("rvc-mode");
      $("stepsDescription").textContent = "当前 RVC 模型不使用扩散步数；音高调整仍然有效。";
    } else if (profileEngine === "seedvc") {
      $("profileBadge").innerHTML = "<i></i> Seed-VC 参考音色已配置";
      $("profileInstructionsText").textContent = "当前使用 Seed-VC 参考音色模式。参考声音已保存，之后只需上传歌曲。";
      $("referenceSetup").classList.remove("hidden");
      $("stepsSetting").classList.remove("hidden");
      $("settingsGrid").classList.remove("rvc-mode");
      $("stepsDescription").textContent = "越高通常越慢，建议先使用 40。";
    } else {
      $("profileBadge").innerHTML = "<i></i> 等待配置角色模型";
      if (profile && profile.rvc_model_ready && !profile.rvc_runtime_ready) {
        $("profileInstructionsText").textContent = "已检测到若叶睦 RVC 权重，但尚未安装 RVC 运行环境。请先在服务器执行 bash scripts/install_rvc.sh。";
      } else {
        $("profileInstructionsText").textContent = "推荐先执行 bash scripts/install_rvc.sh 安装 RVC 运行环境，再在主环境运行 python scripts/download_mutsumi_rvc.py --accept-unofficial-model-terms 下载模型；也可以上传 3–25 秒参考声音使用 Seed-VC。";
      }
      $("referenceSetup").classList.remove("hidden");
      $("stepsSetting").classList.remove("hidden");
      $("settingsGrid").classList.remove("rvc-mode");
      $("stepsDescription").textContent = "越高通常越慢，建议先使用 40。";
    }
    $("saveProfileBtn").textContent = profileEngine === "seedvc" ? "更新参考音色" : "保存参考音色";
    updateConvertButton();
  } catch (error) {
    profileReady = false;
    profileEngine = null;
    updateConvertButton();
  }
}
function updateConvertButton() {
  $("convertBtn").disabled = !(sourceFile && profileReady && $("rightsConsent").checked);
  $("saveProfileBtn").disabled = !(referenceFile && $("referenceConsent").checked);
}
function setSelectedSource(file) {
  sourceFile = file || null;
  if (sourcePreviewUrl) URL.revokeObjectURL(sourcePreviewUrl);
  sourcePreviewUrl = null;
  if (!sourceFile) {
    $("sourceMeta").classList.add("hidden");
    $("sourcePreview").classList.add("hidden");
    $("sourceFileName").textContent = "将音频拖到这里，或点击上传";
  } else {
    $("sourceMeta").classList.remove("hidden");
    $("sourceMetaName").textContent = sourceFile.name;
    $("sourceMetaSize").textContent = formatBytes(sourceFile.size);
    $("sourceFileName").textContent = "音频已选择";
    sourcePreviewUrl = URL.createObjectURL(sourceFile);
    $("sourcePreview").src = sourcePreviewUrl;
    $("sourcePreview").classList.remove("hidden");
  }
  updateConvertButton();
}
function setSelectedReference(file) {
  referenceFile = file || null;
  if (referencePreviewUrl) URL.revokeObjectURL(referencePreviewUrl);
  referencePreviewUrl = null;
  $("referencePreview").classList.toggle("hidden", !referenceFile);
  $("referenceFileName").textContent = referenceFile ? referenceFile.name : "选择参考音频";
  if (referenceFile) {
    referencePreviewUrl = URL.createObjectURL(referenceFile);
    $("referencePreview").src = referencePreviewUrl;
  }
  updateConvertButton();
}
$("sourceFile").addEventListener("change", (event) => setSelectedSource(event.target.files[0]));
$("referenceFile").addEventListener("change", (event) => setSelectedReference(event.target.files[0]));
$("clearSourceBtn").addEventListener("click", () => {
  $("sourceFile").value = "";
  setSelectedSource(null);
});
$("referenceConsent").addEventListener("change", updateConvertButton);
$("rightsConsent").addEventListener("change", updateConvertButton);
$("vocalOnly").addEventListener("change", () => {
  $("modeHint").textContent = $("vocalOnly").checked
    ? "已选择纯人声模式：跳过 Demucs 分离，最终输出只有转换后的人声，不包含伴奏。"
    : "默认按完整歌曲处理：Demucs 自动分离人声与伴奏，转换后重新混音。";
});
$("stepsRange").addEventListener("input", () => {
  $("stepsValue").textContent = $("stepsRange").value;
});
$("pitchRange").addEventListener("input", () => {
  const value = Number($("pitchRange").value);
  $("pitchValue").textContent = (value > 0 ? "+" : "") + value + " 半音";
});
const dropZone = $("dropZone");
dropZone.addEventListener("dragover", (event) => {
  event.preventDefault();
  dropZone.classList.add("dragover");
});
dropZone.addEventListener("dragleave", () => dropZone.classList.remove("dragover"));
dropZone.addEventListener("drop", (event) => {
  event.preventDefault();
  dropZone.classList.remove("dragover");
  const file = event.dataTransfer.files && event.dataTransfer.files[0];
  if (file) setSelectedSource(file);
});

$("saveProfileBtn").addEventListener("click", async () => {
  if (!referenceFile || !$("referenceConsent").checked) return;
  const button = $("saveProfileBtn");
  button.disabled = true;
  button.textContent = "正在保存…";
  setMessage($("profileMessage"), "正在检查并保存参考音频…", false);
  const body = new FormData();
  body.append("file", referenceFile);
  body.append("consent_confirmed", "true");
  try {
    const response = await fetch("/api/profiles/wakaba-mutsumi", { method: "POST", body });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "保存失败");
    setMessage($("profileMessage"), "若叶睦参考音色已保存。之后无需重复上传。", false);
    referenceFile = null;
    $("referenceFile").value = "";
    $("referenceConsent").checked = false;
    $("referencePreview").classList.add("hidden");
    $("referenceFileName").textContent = "选择参考音频";
    await refreshProfile();
  } catch (error) {
    setMessage($("profileMessage"), error.message, true);
  } finally {
    button.textContent = profileReady ? "更新角色音色" : "保存角色音色";
    updateConvertButton();
  }
});

function showProgress() {
  $("progressPanel").classList.remove("hidden");
  $("resultPanel").classList.add("hidden");
  $("progressPanel").scrollIntoView({ behavior: "smooth", block: "nearest" });
}
function renderJob(job) {
  $("progressMessage").textContent = job.message || "正在处理";
  $("progressPercent").textContent = (job.progress || 0) + "%";
  $("progressBar").style.width = (job.progress || 0) + "%";
  $("jobLogs").textContent = (job.logs || []).join("\n") || "等待任务日志…";
  const stages = ["separating", "converting", "mixing"];
  const order = { queued: -1, preparing: -1, separating: 0, converting: 1, mixing: 2, exporting: 2, completed: 3, failed: -1 };
  const current = order[job.stage] === undefined ? -1 : order[job.stage];
  document.querySelectorAll(".pipeline-steps span").forEach((node) => {
    const index = stages.indexOf(node.dataset.stage);
    node.classList.toggle("active", index === current && job.status !== "completed");
    node.classList.toggle("done", job.status === "completed" || index < current);
  });
  if (job.status === "failed") {
    $("progressMessage").textContent = job.error || job.message || "生成失败";
    $("progressMessage").style.color = "#ff9eaa";
    if (pollTimer) clearTimeout(pollTimer);
    $("convertBtn").disabled = false;
    resetConvertButton();
  }
  if (job.status === "completed") {
    if (pollTimer) clearTimeout(pollTimer);
    $("progressMessage").style.color = "#9be4d0";
    $("resultPanel").classList.remove("hidden");
    $("resultAudio").src = job.download_url;
    $("downloadBtn").href = job.download_url;
    $("downloadBtn").download = "若叶睦翻唱." + (job.output_format || "mp3");
    $("resultPanel").scrollIntoView({ behavior: "smooth", block: "nearest" });
    $("convertBtn").disabled = false;
    resetConvertButton();
  }
}
async function pollJob(jobId) {
  try {
    const response = await fetch("/api/jobs/" + encodeURIComponent(jobId));
    const job = await response.json();
    if (!response.ok) throw new Error(job.detail || "无法获取任务状态");
    renderJob(job);
    if (job.status === "queued" || job.status === "running") {
      pollTimer = setTimeout(() => pollJob(jobId), 1800);
    }
  } catch (error) {
    $("progressMessage").textContent = error.message;
    $("convertBtn").disabled = false;
    resetConvertButton();
  }
}
$("convertBtn").addEventListener("click", async () => {
  if (!sourceFile || !profileReady || !$("rightsConsent").checked) return;
  const button = $("convertBtn");
  button.disabled = true;
  button.innerHTML = "<span>♫</span> 正在提交任务…";
  const body = new FormData();
  body.append("file", sourceFile);
  body.append("profile_id", "wakaba-mutsumi");
  body.append("source_is_vocal", $("vocalOnly").checked ? "true" : "false");
  body.append("pitch_shift", $("pitchRange").value);
  body.append("diffusion_steps", $("stepsRange").value);
  body.append("output_format", document.querySelector('input[name="format"]:checked').value);
  body.append("rights_confirmed", "true");
  try {
    const response = await fetch("/api/convert", { method: "POST", body });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "任务提交失败");
    activeJobId = data.job_id;
    showProgress();
    $("progressMessage").style.color = "";
    $("convertBtn").innerHTML = "<span>♫</span> 正在生成…";
    await pollJob(activeJobId);
  } catch (error) {
    alert(error.message);
    button.disabled = false;
    resetConvertButton();
  }
});
refreshHealth();
refreshProfile();
setInterval(refreshHealth, 30000);
