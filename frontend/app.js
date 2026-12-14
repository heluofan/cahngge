const $ = (id) => document.getElementById(id);
const SERVER_URL_KEY = "cahngge.serverUrl";
const SERVER_TOKEN_KEY = "cahngge.serverToken";
const SERVER_TOKEN_SESSION_KEY = "cahngge.serverToken.session";
const OUTPUT_DIR_KEY = "cahngge.outputDir";
const DEPLOY_TOKEN_KEY = "cahngge.deployAgentToken";
const DEPLOY_TOKEN_SESSION_KEY = "cahngge.deployAgentToken.session";
const DEPLOY_PATH_KEY = "cahngge.deployPath";

let sourceFile = null;
let referenceFile = null;
let activeJobId = null;
let sourcePreviewUrl = null;
let referencePreviewUrl = null;
let resultObjectUrl = null;
let pollTimer = null;
const artifactObjectUrls = {};
const pitchObjectUrls = new Map();
const pitchOutputCards = new Map();
let pitchOutputJobId = null;
let profileReady = false;
let profileEngine = null;
let serverBaseUrl = (localStorage.getItem(SERVER_URL_KEY) || "").replace(/\/+$/, "");
let serverToken = sessionStorage.getItem(SERVER_TOKEN_SESSION_KEY) || "";
let serverConnected = false;
let lastTestPassed = false;
let testedUrl = "";
let testedToken = "";
let remoteCurrentPath = ".";
let selectedOutputPath = localStorage.getItem(OUTPUT_DIR_KEY) || "outputs";
let deployAgentToken = sessionStorage.getItem(DEPLOY_TOKEN_SESSION_KEY) || "";
let deployAgentConnected = false;
let deployRoot = "/data/heluofan";
let deployCurrentPath = "/data/heluofan";
let deployTargetPath = localStorage.getItem(DEPLOY_PATH_KEY) || "/data/heluofan/cahngge";
let deployPollTimer = null;
let deployGpuDevices = [];

function formatBytes(bytes) {
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(0) + " KB";
  return (bytes / 1024 / 1024).toFixed(1) + " MB";
}
function isVideoFile(file) {
  if (!file) return false;
  return (file.type || "").startsWith("video/") || /\.(mp4|mov|m4v|mkv|webm|avi)$/i.test(file.name || "");
}
function updateSourceModeHint() {
  const video = isVideoFile(sourceFile);
  const inputIsVocal = $("vocalOnly").checked;
  const outputIsVocalOnly = $("outputVocalOnly").checked;
  const inputHint = inputIsVocal
    ? "你已声明输入文件本身就是分离好的纯人声；只有 vocals.wav 这类文件才勾选。完整抖音视频/歌曲必须保持关闭，否则伴奏会直接进入 RVC。"
    : video
      ? "完整视频：服务器先提取音轨，再用 服务器配置的分离模型提取人声；不要勾选「输入已经是纯人声」。"
      : "完整歌曲：服务器先用 服务器配置的分离模型提取人声；如果上传的是已分离 vocals.wav，才勾选「输入已经是纯人声」。";
  const outputHint = outputIsVocalOnly
    ? "成品只保留转换后的人声，不混入伴奏（推荐先这样试听）。"
    : "成品会尝试把原伴奏混回转换后的人声。";
  $("modeHint").textContent = inputHint + " " + outputHint;
}
function setMessage(node, message, isError) {
  node.textContent = message || "";
  node.classList.toggle("error", Boolean(isError));
}
function resetConvertButton() {
  $("convertBtn").innerHTML =
    "<span>♫</span> <span id='convertBtnText'>" + convertButtonLabel() +
    "</span> <span class='button-arrow'>→</span>";
}
function setHealth(ready, message) {
  $("healthDot").parentElement.classList.toggle("ready", Boolean(ready));
  $("healthText").textContent = message;
}
function normalizeServerUrl(value) {
  return (value || "").trim().replace(/\/+$/, "");
}
function apiUrl(path) {
  return serverBaseUrl + (path.startsWith("/") ? path : "/" + path);
}
function apiFetch(path, options) {
  if (!serverConnected || !serverBaseUrl || !serverToken) {
    return Promise.reject(new Error("请先在服务器设置中连接 5090 GPU 服务器。"));
  }
  const requestOptions = options ? { ...options } : {};
  const headers = new Headers(requestOptions.headers || {});
  headers.set("Authorization", "Bearer " + serverToken);
  requestOptions.headers = headers;
  return fetch(apiUrl(path), requestOptions);
}
function updateServerConnectionUi(connected, label) {
  serverConnected = Boolean(connected);
  $("openServerSettings").classList.toggle("connected", serverConnected);
  $("serverConnectionLabel").textContent = label || (serverConnected ? "5090 服务器已连接" : "连接 5090 服务器");
  $("serverConnectionDot").style.background = serverConnected ? "#9be4d0" : "#d5a65f";
  $("serverConnectionDot").style.boxShadow = serverConnected ? "0 0 9px #9be4d0" : "0 0 9px #d5a65f";
  updateConvertButton();
}
function openServerSettings() {
  $("serverSettingsModal").classList.remove("hidden");
  $("serverUrlInput").value = window.location.origin;
  $("serverTokenInput").value = serverToken;
  $("deployAgentTokenInput").value = deployAgentToken;
  $("sshHostInput").value = localStorage.getItem("cahngge.ssh.host") || $("sshHostInput").value;
  $("sshPortInput").value = localStorage.getItem("cahngge.ssh.port") || $("sshPortInput").value;
  $("sshUsernameInput").value = localStorage.getItem("cahngge.ssh.username") || $("sshUsernameInput").value;
  $("sshDeployRootInput").value = localStorage.getItem("cahngge.ssh.root") || $("sshDeployRootInput").value;
  $("rememberServerToken").checked = false;
  $("rememberDeployAgentToken").checked = false;
  $("remoteFolderSection").classList.toggle("hidden", !serverConnected);
  $("deployPanel").classList.toggle("hidden", !deployAgentConnected);
}
function closeServerSettings() {
  $("serverSettingsModal").classList.add("hidden");
}
function checkSecureServerUrl(value) {
  let parsed;
  try {
    parsed = new URL(value);
  } catch {
    throw new Error("服务器地址格式不正确，请填写完整地址，例如 https://gpu.example.com。");
  }
  if (parsed.protocol !== "https:" && !["localhost", "127.0.0.1"].includes(parsed.hostname)) {
    throw new Error("远程服务器必须使用 HTTPS。请先为 5090 服务器配置 HTTPS 反向代理。");
  }
  if (parsed.username || parsed.password) {
    throw new Error("请不要把用户名或密码写进服务器 URL。");
  }
  return parsed.origin + parsed.pathname.replace(/\/+$/, "");
}
async function testServerConnection() {
  const url = checkSecureServerUrl(normalizeServerUrl($("serverUrlInput").value));
  const token = $("serverTokenInput").value.trim();
  if (!token) throw new Error("请填写服务器 API 密钥。");
  $("testServerConnectionBtn").disabled = true;
  $("testServerConnectionBtn").textContent = "正在连接…";
  $("saveServerConnectionBtn").disabled = true;
  setMessage($("serverConnectionMessage"), "正在检测 SSH 隧道、API 密钥和 GPU 状态…", false);
  try {
    const response = await fetch(url + "/api/health", {
      headers: { Authorization: "Bearer " + token }
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || ("服务器返回 HTTP " + response.status));
    if (!data.ok) throw new Error("服务器 API 没有返回正常状态。");
    lastTestPassed = true;
    testedUrl = url;
    testedToken = token;
    $("saveServerConnectionBtn").disabled = false;
    const gpuText = (data.gpu_names || []).join("、") || (data.cuda_available ? "NVIDIA GPU" : "未检测到 CUDA GPU");
    setMessage(
      $("serverConnectionMessage"),
      "连接成功 · 物理 GPU " + (data.selected_physical_gpu_id === undefined ? "?" : data.selected_physical_gpu_id) + " · " + gpuText + (data.profile_engine === "rvc" ? " · 若叶睦 RVC 已就绪" : " · 角色模型待检查"),
      false
    );
    return data;
  } finally {
    $("testServerConnectionBtn").disabled = false;
    $("testServerConnectionBtn").textContent = "测试连接";
  }
}
async function saveServerConnection() {
  if (!lastTestPassed) return;
  serverBaseUrl = testedUrl;
  serverToken = testedToken;
  localStorage.setItem(SERVER_URL_KEY, serverBaseUrl);
  localStorage.removeItem(SERVER_TOKEN_KEY);
  sessionStorage.setItem(SERVER_TOKEN_SESSION_KEY, serverToken);
  updateServerConnectionUi(true, "5090 服务器已连接");
  $("remoteFolderSection").classList.remove("hidden");
  try {
    await browseRemoteFolders(selectedOutputPath);
  } catch {
    selectedOutputPath = "outputs";
    localStorage.setItem(OUTPUT_DIR_KEY, selectedOutputPath);
    await browseRemoteFolders("outputs");
  }
  updateOutputFolderLabel();
  await refreshHealth();
  await refreshProfile();
}
function updateOutputFolderLabel() {
  $("outputFolderLabel").textContent = "工作区 / " + selectedOutputPath;
  $("remoteFolderSelection").textContent = selectedOutputPath;
}
async function browseRemoteFolders(path) {
  const response = await apiFetch("/api/storage/browse?path=" + encodeURIComponent(path || "."));
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "读取服务器目录失败。");
  remoteCurrentPath = data.current || ".";
  $("remoteFolderCurrent").textContent = data.workspace_label + " / " + (remoteCurrentPath === "." ? "根目录" : remoteCurrentPath);
  $("remoteFolderUpBtn").disabled = !data.parent;
  $("remoteFolderList").replaceChildren();
  if (!data.directories || data.directories.length === 0) {
    const empty = document.createElement("div");
    empty.className = "folder-empty";
    empty.textContent = "当前目录没有子文件夹。你可以在下面新建文件夹，或直接选择当前目录。";
    $("remoteFolderList").appendChild(empty);
  } else {
    data.directories.forEach((folder) => {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "folder-item";
      const name = document.createElement("span");
      name.textContent = "📁  " + folder.name;
      const action = document.createElement("span");
      action.textContent = "进入 →";
      row.append(name, action);
      row.addEventListener("click", () => browseRemoteFolders(folder.path).catch(showFolderError));
      $("remoteFolderList").appendChild(row);
    });
  }
  $("remoteFolderSelection").textContent = selectedOutputPath;
}
function showFolderError(error) {
  setMessage($("serverConnectionMessage"), error.message || "服务器目录操作失败。", true);
}
async function createRemoteFolder() {
  const name = $("newRemoteFolderName").value.trim();
  if (!name) {
    showFolderError(new Error("请先填写新文件夹名称。"));
    return;
  }
  $("createRemoteFolderBtn").disabled = true;
  try {
    const response = await apiFetch("/api/storage/mkdir", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ parent: remoteCurrentPath, name })
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "新建文件夹失败。");
    $("newRemoteFolderName").value = "";
    await browseRemoteFolders(remoteCurrentPath);
    setMessage($("serverConnectionMessage"), "文件夹已在 GPU 服务器创建。", false);
  } catch (error) {
    showFolderError(error);
  } finally {
    $("createRemoteFolderBtn").disabled = false;
  }
}
function chooseCurrentRemoteFolder() {
  selectedOutputPath = remoteCurrentPath;
  localStorage.setItem(OUTPUT_DIR_KEY, selectedOutputPath);
  updateOutputFolderLabel();
  setMessage($("serverConnectionMessage"), "输出目录已设置为：工作区 / " + selectedOutputPath, false);
}
function updateConvertButton() {
  const missing = [];
  if (!serverConnected) missing.push("连接 GPU 服务器");
  if (!sourceFile) missing.push("上传歌曲或视频");
  if (!profileReady) missing.push("等待角色模型就绪");
  if (!pitchSelection.size) missing.push("勾选要生成的音高");
  const ready = missing.length === 0;
  $("convertBtn").disabled = !ready;
  const hint = $("convertHint");
  if (hint) {
    hint.textContent = ready ? "" : "还不能开始：请先" + missing.join("、");
    hint.classList.toggle("hidden", ready);
  }
  $("saveProfileBtn").disabled = !(serverConnected && referenceFile);
}
async function refreshHealth() {
  if (!serverConnected) {
    setHealth(false, "请先连接 5090 服务器");
    return;
  }
  try {
    const response = await apiFetch("/api/health");
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "服务不可用");
    const hasRuntime = Boolean(data.seedvc_installed || data.rvc_installed);
    if (!hasRuntime) {
      setHealth(false, "服务器尚未安装推理引擎");
    } else if (!data.ffmpeg || !data.ffprobe) {
      setHealth(false, "服务器缺少 FFmpeg");
    } else if (!data.cuda_available) {
      setHealth(false, "服务器未检测到 CUDA");
    } else if (data.profile_engine === "rvc") {
      setHealth(true, "物理 GPU " + (data.selected_physical_gpu_id === undefined ? "?" : data.selected_physical_gpu_id) + " · " + (data.gpu_names || ["GPU"])[0] + " · 若叶睦 RVC 已就绪");
    } else {
      setHealth(true, "物理 GPU " + (data.selected_physical_gpu_id === undefined ? "?" : data.selected_physical_gpu_id) + " · " + (data.gpu_names || ["GPU"])[0] + " · 推理引擎已连接");
    }
  } catch (error) {
    updateServerConnectionUi(false, "服务器连接中断");
    setHealth(false, error.message || "无法连接服务器");
  }
}
async function refreshProfile() {
  if (!serverConnected) {
    profileReady = false;
    profileEngine = null;
    updateConvertButton();
    return;
  }
  try {
    const response = await apiFetch("/api/profiles");
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "读取角色档案失败");
    const profile = (data.profiles || []).find((item) => item.id === "wakaba-mutsumi");
    profileReady = Boolean(profile && profile.ready);
    profileEngine = profile ? profile.engine : null;
    $("voiceStylePanel").classList.toggle("hidden", profileEngine !== "rvc");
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
        $("profileInstructionsText").textContent = "服务器需要先安装若叶睦 RVC 模型。模型准备完成后，只需上传歌曲即可翻唱。";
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
    setMessage($("profileMessage"), error.message, true);
  }
}
function deployFetch(path, options) {
  if (!deployAgentConnected || !serverBaseUrl || !deployAgentToken) {
    return Promise.reject(new Error("请先连接服务器部署代理。"));
  }
  const requestOptions = options ? { ...options } : {};
  const headers = new Headers(requestOptions.headers || {});
  headers.set("Authorization", "Bearer " + deployAgentToken);
  requestOptions.headers = headers;
  return fetch(serverBaseUrl + "/deploy" + (path.startsWith("/") ? path : "/" + path), requestOptions);
}
function updateDeployTargetLabel() {
  $("deployTargetPath").textContent = deployTargetPath;
  localStorage.setItem(DEPLOY_PATH_KEY, deployTargetPath);
  updateDeployButton();
}
function updateDeployButton() {
  const gpuSelected = $("deployGpuSelect") && $("deployGpuSelect").value !== "";
  const termsAccepted = $("acceptModelTerms") && $("acceptModelTerms").checked;
  const targetSelected = deployTargetPath && deployTargetPath !== deployRoot;
  if ($("deployServiceBtn")) {
    $("deployServiceBtn").disabled = !(deployAgentConnected && gpuSelected && termsAccepted && targetSelected);
  }
}
function setDeployAgentUi(connected, message) {
  deployAgentConnected = Boolean(connected);
  $("deployPanel").classList.toggle("hidden", !deployAgentConnected);
  $("testDeployAgentBtn").textContent = deployAgentConnected ? "部署代理已连接" : "连接部署代理";
  $("testDeployAgentBtn").classList.toggle("connected", deployAgentConnected);
  if (message) setMessage($("deployAgentMessage"), message, !deployAgentConnected);
  updateDeployButton();
}
function populateDeployGpuOptions(devices, defaultGpuId) {
  deployGpuDevices = Array.isArray(devices) ? devices : [];
  const select = $("deployGpuSelect");
  select.replaceChildren();
  deployGpuDevices.forEach((gpu) => {
    const option = document.createElement("option");
    option.value = String(gpu.id);
    option.textContent = "GPU " + gpu.id + " · " + gpu.name;
    select.appendChild(option);
  });
  const preferred = deployGpuDevices.some((gpu) => gpu.id === Number(defaultGpuId))
    ? String(defaultGpuId)
    : (deployGpuDevices[0] ? String(deployGpuDevices[0].id) : "");
  if (preferred) select.value = preferred;
  const selected = deployGpuDevices.find((gpu) => String(gpu.id) === select.value);
  $("deployGpuInfo").textContent = selected
    ? "显存 " + (selected.memory_used_mb / 1024).toFixed(1) + "/" + (selected.memory_total_mb / 1024).toFixed(1) + " GB · GPU 利用率 " + selected.utilization_pct + "%"
    : "没有检测到 NVIDIA GPU。请检查服务器驱动和 nvidia-smi。";
  updateDeployButton();
}
async function testDeployAgentConnection() {
  const url = checkSecureServerUrl(normalizeServerUrl($("serverUrlInput").value));
  const token = $("deployAgentTokenInput").value.trim();
  if (!token) throw new Error("请填写部署代理密钥。");
  $("testDeployAgentBtn").disabled = true;
  $("testDeployAgentBtn").textContent = "正在检测…";
  setMessage($("deployAgentMessage"), "正在连接部署代理并读取服务器 GPU…", false);
  try {
    const response = await fetch(url + "/deploy/health", {
      headers: { Authorization: "Bearer " + token }
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error(data.detail || ("部署代理返回 HTTP " + response.status));
    serverBaseUrl = url;
    deployAgentToken = token;
    deployRoot = data.deploy_root || "/data/heluofan";
    deployCurrentPath = deployRoot;
    if (data.last_target_dir) {
      deployTargetPath = data.last_target_dir;
    } else if (!localStorage.getItem(DEPLOY_PATH_KEY)) {
      deployTargetPath = deployRoot + "/cahngge";
    }
    $("serverUrlInput").value = serverBaseUrl;
    $("deployFolderCurrent").textContent = deployCurrentPath;
    populateDeployGpuOptions(data.gpu_devices || [], data.default_gpu_id === undefined ? 2 : data.default_gpu_id);
    localStorage.removeItem(DEPLOY_TOKEN_KEY);
    sessionStorage.setItem(DEPLOY_TOKEN_SESSION_KEY, deployAgentToken);
    localStorage.setItem(SERVER_URL_KEY, serverBaseUrl);
    setDeployAgentUi(true, "SSH 隧道已建立 · " + (data.gpu_devices || []).length + " 张 GPU · 默认 GPU " + data.default_gpu_id);
    updateDeployTargetLabel();
    await browseDeployFolders(deployCurrentPath);
    if (data.api_token) {
      $("serverTokenInput").value = data.api_token;
      lastTestPassed = false;
      try {
        await testServerConnection();
        await saveServerConnection();
      } catch (error) {
        setMessage($("serverConnectionMessage"), "SSH 已连接，但翻唱 API 尚未就绪：" + (error.message || ""), true);
      }
    }
    return data;
  } finally {
    $("testDeployAgentBtn").disabled = false;
    $("testDeployAgentBtn").textContent = deployAgentConnected ? "部署代理已连接" : "连接部署代理";
  }
}
async function browseDeployFolders(path) {
  const response = await deployFetch("/browse?path=" + encodeURIComponent(path || deployRoot));
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "读取部署目录失败。");
  deployCurrentPath = data.current || deployRoot;
  $("deployFolderCurrent").textContent = deployCurrentPath;
  $("deployFolderUpBtn").disabled = !data.parent;
  $("deployFolderList").replaceChildren();
  if (!data.directories || data.directories.length === 0) {
    const empty = document.createElement("div");
    empty.className = "folder-empty";
    empty.textContent = "当前目录没有子文件夹。可在下方新建项目文件夹。";
    $("deployFolderList").appendChild(empty);
  } else {
    data.directories.forEach((folder) => {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "folder-item";
      const name = document.createElement("span");
      name.textContent = "📁  " + folder.name;
      const action = document.createElement("span");
      action.textContent = "进入 →";
      row.append(name, action);
      row.addEventListener("click", () => browseDeployFolders(folder.path).catch(showDeployError));
      $("deployFolderList").appendChild(row);
    });
  }
  updateDeployButton();
}
function showDeployError(error) {
  setMessage($("deployAgentMessage"), error.message || "部署操作失败。", true);
}
async function createDeployFolder() {
  const name = $("newDeployFolderName").value.trim();
  if (!name) {
    showDeployError(new Error("请填写新文件夹名称。"));
    return;
  }
  $("createDeployFolderBtn").disabled = true;
  try {
    const response = await deployFetch("/mkdir", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ parent: deployCurrentPath, name })
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "创建项目文件夹失败。");
    $("newDeployFolderName").value = "";
    deployTargetPath = deployCurrentPath.replace(/\/$/, "") + "/" + name;
    updateDeployTargetLabel();
    await browseDeployFolders(deployCurrentPath);
    setMessage($("deployAgentMessage"), "项目文件夹已创建并选为部署目录。", false);
  } catch (error) {
    showDeployError(error);
  } finally {
    $("createDeployFolderBtn").disabled = false;
  }
}
function chooseCurrentDeployFolder() {
  if (!deployCurrentPath || deployCurrentPath === deployRoot) {
    showDeployError(new Error("请先进入一个项目子文件夹，不能直接把部署根目录作为项目目录。"));
    return;
  }
  deployTargetPath = deployCurrentPath;
  updateDeployTargetLabel();
  setMessage($("deployAgentMessage"), "部署目录已选择：" + deployTargetPath, false);
}
function renderDeployJob(job) {
  $("deployProgressPanel").classList.remove("hidden");
  $("deployProgressMessage").textContent = job.message || "正在部署";
  $("deployProgressPercent").textContent = (job.progress || 0) + "%";
  $("deployProgressBar").style.width = (job.progress || 0) + "%";
  $("deployLogs").textContent = (job.logs || []).join("\n") || "等待部署日志…";
  if (job.status === "failed") {
    if (deployPollTimer) clearTimeout(deployPollTimer);
    $("deployProgressMessage").textContent = job.error || job.message || "部署失败";
    $("deployProgressMessage").style.color = "#ff9eaa";
    $("deployServiceBtn").disabled = false;
    updateDeployButton();
  }
  if (job.status === "completed") {
    if (deployPollTimer) clearTimeout(deployPollTimer);
    $("deployProgressMessage").textContent = "部署成功 · GPU " + job.gpu_id + " · " + (job.gpu_name || "");
    $("deployProgressMessage").style.color = "#9be4d0";
    $("serverTokenInput").value = job.api_token || "";
    lastTestPassed = true;
    testedUrl = serverBaseUrl;
    testedToken = job.api_token || "";
    saveServerConnection()
      .then(() => {
        setMessage($("serverConnectionMessage"), "翻唱服务已自动连接。现在可以上传歌曲并点击若叶睦翻唱。", false);
      })
      .catch((error) => setMessage($("serverConnectionMessage"), error.message, true));
    $("deployServiceBtn").disabled = false;
  }
}
async function pollDeployJob(jobId) {
  try {
    const response = await deployFetch("/jobs/" + encodeURIComponent(jobId));
    const job = await response.json();
    if (!response.ok) throw new Error(job.detail || "无法读取部署进度。");
    renderDeployJob(job);
    if (job.status === "queued" || job.status === "running") {
      deployPollTimer = setTimeout(() => pollDeployJob(jobId), 2000);
    }
  } catch (error) {
    $("deployProgressMessage").textContent = error.message || "读取部署进度失败。";
    $("deployProgressMessage").style.color = "#ff9eaa";
    $("deployServiceBtn").disabled = false;
    updateDeployButton();
  }
}
async function deployVoiceService() {
  if (!deployAgentConnected) return;
  const gpuId = Number($("deployGpuSelect").value);
  if (!$("acceptModelTerms").checked) {
    showDeployError(new Error("请先确认已阅读社区模型使用条件。"));
    return;
  }
  $("deployServiceBtn").disabled = true;
  $("deployProgressPanel").classList.remove("hidden");
  $("deployProgressMessage").textContent = "正在提交部署任务…";
  $("deployProgressMessage").style.color = "";
  $("deployProgressPercent").textContent = "0%";
  $("deployProgressBar").style.width = "0%";
  $("deployLogs").textContent = "正在连接服务器部署代理…";
  try {
    const response = await deployFetch("/deploy", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        target_dir: deployTargetPath,
        gpu_id: gpuId,
        accept_model_terms: true
      })
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "部署任务提交失败。");
    await pollDeployJob(data.job_id);
  } catch (error) {
    $("deployProgressMessage").textContent = error.message || "部署任务提交失败。";
    $("deployProgressMessage").style.color = "#ff9eaa";
    $("deployServiceBtn").disabled = false;
    updateDeployButton();
  }
}
function initializeDeploySettings() {
  serverBaseUrl = window.location.origin;
  $("serverUrlInput").value = serverBaseUrl;
  $("deployAgentTokenInput").value = deployAgentToken;
  $("rememberDeployAgentToken").checked = false;
  $("sshHostInput").value = localStorage.getItem("cahngge.ssh.host") || $("sshHostInput").value;
  $("sshPortInput").value = localStorage.getItem("cahngge.ssh.port") || $("sshPortInput").value;
  $("sshUsernameInput").value = localStorage.getItem("cahngge.ssh.username") || $("sshUsernameInput").value;
  $("sshDeployRootInput").value = localStorage.getItem("cahngge.ssh.root") || $("sshDeployRootInput").value;
  updateDeployTargetLabel();
}

function setSelectedSource(file) {
  sourceFile = file || null;
  if (sourcePreviewUrl) URL.revokeObjectURL(sourcePreviewUrl);
  sourcePreviewUrl = null;
  $("sourcePreview").pause();
  $("sourceVideoPreview").pause();
  $("sourcePreview").removeAttribute("src");
  $("sourceVideoPreview").removeAttribute("src");
  $("sourcePreview").classList.add("hidden");
  $("sourceVideoPreview").classList.add("hidden");

  if (!sourceFile) {
    $("sourceMeta").classList.add("hidden");
    $("sourceMetaIcon").textContent = "♫";
    $("sourceFileName").textContent = "将音频或视频拖到这里，或点击上传";
  } else {
    const video = isVideoFile(sourceFile);
    $("sourceMeta").classList.remove("hidden");
    $("sourceMetaName").textContent = sourceFile.name;
    $("sourceMetaSize").textContent = formatBytes(sourceFile.size) + (video ? " · 视频，服务器将自动提取音轨" : " · 音频文件");
    $("sourceMetaIcon").textContent = video ? "▶" : "♫";
    $("sourceFileName").textContent = video ? "视频已选择，将自动提取音轨" : "音频已选择";
    sourcePreviewUrl = URL.createObjectURL(sourceFile);
    if (video) {
      $("sourceVideoPreview").src = sourcePreviewUrl;
      $("sourceVideoPreview").classList.remove("hidden");
      $("sourceVideoPreview").load();
    } else {
      $("sourcePreview").src = sourcePreviewUrl;
      $("sourcePreview").classList.remove("hidden");
      $("sourcePreview").load();
    }
  }
  updateSourceModeHint();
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

$("testDeployAgentBtn").addEventListener("click", async () => {
  try {
    await testDeployAgentConnection();
  } catch (error) {
    setDeployAgentUi(false, error.message || "部署代理连接失败");
  }
});
$("deployAgentTokenInput").addEventListener("input", () => {
  setDeployAgentUi(false, "部署密钥已修改，请重新连接。");
});
$("refreshDeployFoldersBtn").addEventListener("click", () => browseDeployFolders(deployCurrentPath).catch(showDeployError));
$("deployFolderUpBtn").addEventListener("click", () => {
  const parent = deployCurrentPath === deployRoot ? null : deployCurrentPath.split("/").slice(0, -1).join("/") || deployRoot;
  if (parent) browseDeployFolders(parent).catch(showDeployError);
});
$("createDeployFolderBtn").addEventListener("click", createDeployFolder);
$("newDeployFolderName").addEventListener("keydown", (event) => {
  if (event.key === "Enter") createDeployFolder();
});
$("selectDeployFolderBtn").addEventListener("click", chooseCurrentDeployFolder);
$("deployGpuSelect").addEventListener("change", () => {
  const selected = deployGpuDevices.find((gpu) => String(gpu.id) === $("deployGpuSelect").value);
  $("deployGpuInfo").textContent = selected
    ? "显存 " + (selected.memory_used_mb / 1024).toFixed(1) + "/" + (selected.memory_total_mb / 1024).toFixed(1) + " GB · GPU 利用率 " + selected.utilization_pct + "%"
    : "未选择 GPU。";
  updateDeployButton();
});
$("acceptModelTerms").addEventListener("change", updateDeployButton);
$("deployServiceBtn").addEventListener("click", deployVoiceService);
$("connectSshBtn").addEventListener("click", connectSshServer);
$("disconnectSshBtn").addEventListener("click", disconnectSshServer);

$("openServerSettings").addEventListener("click", openServerSettings);
$("chooseOutputFolderBtn").addEventListener("click", () => {
  openServerSettings();
  if (serverConnected) browseRemoteFolders(selectedOutputPath).catch(showFolderError);
});
$("closeServerSettings").addEventListener("click", closeServerSettings);
$("serverSettingsBackdrop").addEventListener("click", closeServerSettings);
$("testServerConnectionBtn").addEventListener("click", async () => {
  lastTestPassed = false;
  try {
    await testServerConnection();
  } catch (error) {
    setMessage($("serverConnectionMessage"), error.message || "连接失败。", true);
  }
});
$("saveServerConnectionBtn").addEventListener("click", () => {
  saveServerConnection().catch(showFolderError);
});
function invalidateTestedConnection() {
  lastTestPassed = false;
  $("saveServerConnectionBtn").disabled = true;
  updateServerConnectionUi(false, "连接信息已修改");
  setHealth(false, "请重新测试服务器连接");
}
$("serverUrlInput").addEventListener("input", () => {
  invalidateTestedConnection();
  setDeployAgentUi(false, "服务器地址已修改，请重新连接部署代理。");
});
$("serverTokenInput").addEventListener("input", invalidateTestedConnection);
$("refreshRemoteFoldersBtn").addEventListener("click", () => browseRemoteFolders(remoteCurrentPath).catch(showFolderError));
$("remoteFolderUpBtn").addEventListener("click", async () => {
  if (remoteCurrentPath === ".") return;
  const parts = remoteCurrentPath.split("/").filter(Boolean);
  parts.pop();
  await browseRemoteFolders(parts.length ? parts.join("/") : ".");
});
$("createRemoteFolderBtn").addEventListener("click", createRemoteFolder);
$("newRemoteFolderName").addEventListener("keydown", (event) => {
  if (event.key === "Enter") createRemoteFolder();
});
$("selectRemoteFolderBtn").addEventListener("click", chooseCurrentRemoteFolder);

$("sourceFile").addEventListener("change", (event) => setSelectedSource(event.target.files[0]));
$("referenceFile").addEventListener("change", (event) => setSelectedReference(event.target.files[0]));
$("clearSourceBtn").addEventListener("click", () => {
  $("sourceFile").value = "";
  setSelectedSource(null);
});
$("vocalOnly").addEventListener("change", updateSourceModeHint);
$("outputVocalOnly").addEventListener("change", updateSourceModeHint);
updateSourceModeHint();
$("stepsRange").addEventListener("input", () => {
  $("stepsValue").textContent = $("stepsRange").value;
});
const voicePresets = {
  original: [1.00, 0, 0, 0.55, 0.40, 0.25, "rmvpe"],
  cute: [1.06, 1.0, -0.5, 0.55, 0.40, 0.25, "rmvpe"],
  soft: [1.09, 0.5, -1.0, 0.55, 0.35, 0.25, "rmvpe"],
  young: [1.12, 0.5, -1.5, 0.55, 0.35, 0.25, "rmvpe"],
};
const styleControls = [
  ["formantRange", "formantValue", 2, "×"], ["brightnessRange", "brightnessValue", 1, " dB"],
  ["warmthRange", "warmthValue", 1, " dB"], ["indexRange", "indexValue", 2, ""],
  ["protectRange", "protectValue", 2, ""], ["rmsRange", "rmsValue", 2, ""],
];
function updateVoiceStyleLabels() {
  for (const [id, label, digits, suffix] of styleControls) {
    const v = Number($(id).value);
    $(label).textContent = (suffix === " dB" && v > 0 ? "+" : "") + v.toFixed(digits) + suffix;
  }
}
for (const [id] of styleControls) {
  $(id).addEventListener("input", () => { $("voicePreset").value = "custom"; updateVoiceStyleLabels(); });
}
$("f0Method").addEventListener("change", () => { $("voicePreset").value = "custom"; });
$("voicePreset").addEventListener("change", () => {
  const values = voicePresets[$("voicePreset").value];
  if (!values) return;
  styleControls.forEach(([id], i) => { $(id).value = String(values[i]); });
  $("f0Method").value = values[6];
  updateVoiceStyleLabels();
});
updateVoiceStyleLabels();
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
  if (!referenceFile || !serverConnected) return;
  const button = $("saveProfileBtn");
  button.disabled = true;
  button.textContent = "正在保存…";
  setMessage($("profileMessage"), "正在检查并保存参考音频到 GPU 服务器…", false);
  const body = new FormData();
  body.append("file", referenceFile);
  body.append("consent_confirmed", "true");
  try {
    const response = await apiFetch("/api/profiles/wakaba-mutsumi", { method: "POST", body });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "保存失败");
    setMessage($("profileMessage"), "若叶睦参考音色已保存到 GPU 服务器。之后无需重复上传。", false);
    referenceFile = null;
    $("referenceFile").value = "";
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
  pitchObjectUrls.forEach((url) => URL.revokeObjectURL(url));
  pitchObjectUrls.clear();
  renderPitchOutputs(null);
  if (resultObjectUrl) URL.revokeObjectURL(resultObjectUrl);
  resultObjectUrl = null;
  $("progressPanel").scrollIntoView({ behavior: "smooth", block: "nearest" });
}
// 音高选择：只把勾选的半音发给服务器，没勾的不跑 GPU。
// 选择记在 localStorage，刷新页面不会丢。
const PITCH_OPTIONS = Array.from({ length: 25 }, (_, index) => index - 12);
const PITCH_STORAGE_KEY = "cahngge.pitch.selection";
let pitchSelection = new Set([0]);

function sortedPitchSelection() {
  return [...pitchSelection].sort((a, b) => Math.abs(a) - Math.abs(b) || a - b);
}
function loadPitchSelection() {
  try {
    const raw = JSON.parse(localStorage.getItem(PITCH_STORAGE_KEY) || "null");
    if (Array.isArray(raw)) {
      const picked = raw.filter((value) => PITCH_OPTIONS.includes(value));
      if (picked.length) pitchSelection = new Set(picked);
    }
  } catch (error) {
    // 隐私模式或存储被禁用时用默认值即可。
  }
}
function savePitchSelection() {
  try {
    localStorage.setItem(PITCH_STORAGE_KEY, JSON.stringify(sortedPitchSelection()));
  } catch (error) {
    // 写入失败不影响本次使用。
  }
}
function convertButtonLabel() {
  const count = pitchSelection.size;
  return count ? "生成 " + count + " 个音高版本" : "请先勾选音高";
}
function buildPitchChips() {
  const box = $("pitchChips");
  if (!box || box.childElementCount) return;
  for (const pitch of PITCH_OPTIONS) {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "pitch-chip";
    chip.dataset.pitch = String(pitch);
    chip.textContent = pitchLabel(pitch);
    chip.title = pitch === 0 ? "原调" : pitchLabel(pitch) + " 半音";
    chip.addEventListener("click", () => {
      if (pitchSelection.has(pitch)) pitchSelection.delete(pitch);
      else pitchSelection.add(pitch);
      savePitchSelection();
      paintPitchSelection();
    });
    box.appendChild(chip);
  }
}
function paintPitchSelection() {
  const count = pitchSelection.size;
  for (const chip of document.querySelectorAll("#pitchChips .pitch-chip")) {
    chip.classList.toggle("is-on", pitchSelection.has(Number(chip.dataset.pitch)));
  }
  $("pitchCountLabel").textContent = count ? count + " 个版本" : "未选择";
  const text = $("convertBtnText");
  if (text) text.textContent = convertButtonLabel();
  updateConvertButton();
}
function applyPitchPreset(preset) {
  if (preset === "all") {
    pitchSelection = new Set(PITCH_OPTIONS);
  } else if (preset === "none") {
    pitchSelection = new Set();
  } else {
    const span = Math.abs(Number(preset) || 0);
    pitchSelection = new Set();
    for (let offset = -span; offset <= span; offset += 1) pitchSelection.add(offset);
  }
  savePitchSelection();
  paintPitchSelection();
}
for (const button of document.querySelectorAll(".pitch-preset")) {
  button.addEventListener("click", () => applyPitchPreset(button.dataset.pitchPreset));
}
loadPitchSelection();
buildPitchChips();
paintPitchSelection();

function pitchLabel(pitch) {
  return (pitch > 0 ? "+" : "") + pitch;
}
async function getPitchObjectUrl(jobId, variant) {
  const key = jobId + ":" + variant.pitch_shift;
  if (pitchObjectUrls.has(key)) return pitchObjectUrls.get(key);
  const response = await apiFetch(variant.download_url);
  if (!response.ok) throw new Error("音高 " + pitchLabel(variant.pitch_shift) + " 下载失败。");
  const url = URL.createObjectURL(await response.blob());
  pitchObjectUrls.set(key, url);
  return url;
}
function renderPitchOutputs(job) {
  const list = $("pitchOutputList");
  const jobId = job && job.id ? job.id : null;
  const variants = (job && Array.isArray(job.pitch_variants)) ? job.pitch_variants : [];
  // 有任务数据就按任务里勾选过的半音渲染；还没提交时按当前勾选预览。
  const pitches = variants.length
    ? variants.map((variant) => variant.pitch_shift)
        .sort((a, b) => Math.abs(a) - Math.abs(b) || a - b)
    : sortedPitchSelection();
  const layoutKey = (jobId || "none") + "|" + pitches.join(",");
  if (layoutKey !== pitchOutputJobId || pitchOutputCards.size === 0) {
    pitchOutputJobId = layoutKey;
    pitchOutputCards.clear();
    list.replaceChildren();
    for (const pitch of pitches) {
      const card = document.createElement("article");
      card.className = "pitch-output-card";
      card.dataset.pitch = String(pitch);
      const title = document.createElement("b");
      title.textContent = pitchLabel(pitch) + " 半音" + (pitch === 0 ? " · 原调" : "");
      const status = document.createElement("span");
      status.className = "pitch-output-status is-waiting";
      status.textContent = "待生成";
      const audio = document.createElement("audio");
      audio.controls = true;
      audio.preload = "none";
      audio.hidden = true;
      const preview = document.createElement("button");
      preview.type = "button";
      preview.className = "button button-secondary pitch-preview-button hidden";
      preview.hidden = true;
      preview.textContent = "加载试听";
      preview.addEventListener("click", async () => {
        const variant = card._variant;
        if (!card._jobId || !variant) return;
        preview.disabled = true;
        preview.textContent = "正在加载…";
        try {
          audio.src = await getPitchObjectUrl(card._jobId, variant);
          audio.hidden = false;
          preview.hidden = true;
          preview.classList.add("hidden");
          await audio.play().catch(() => {});
        } catch (error) {
          preview.disabled = false;
          preview.textContent = "加载失败，重试";
          console.error(error);
        }
      });
      const download = document.createElement("a");
      download.href = "#";
      download.className = "pitch-download hidden";
      download.hidden = true;
      download.textContent = "下载此版本";
      download.addEventListener("click", async (event) => {
        event.preventDefault();
        const variant = card._variant;
        if (!card._jobId || !variant) return;
        try {
          const link = document.createElement("a");
          link.href = await getPitchObjectUrl(card._jobId, variant);
          link.download = variant.filename || ("cover_pitch" + pitchLabel(variant.pitch_shift));
          document.body.appendChild(link);
          link.click();
          link.remove();
        } catch (error) {
          alert(error.message);
        }
      });
      card.append(title, status, audio, preview, download);
      list.appendChild(card);
      pitchOutputCards.set(pitch, { card, status, audio, preview, download, signature: "" });
    }
  }

  // 老版本后端没有 pitch_variants，才走"只有一个主成品"的兼容分支。
  const legacySinglePitchJob = Boolean(job) && variants.length === 0;
  const legacyPitch = job ? Number(job.primary_pitch ?? job.pitch_shift ?? 0) : 0;
  const legacyFilename = job && job.saved_path
    ? String(job.saved_path).split(/[\\/]/).pop()
    : "";
  const variantsByPitch = new Map(variants.map((variant) => [variant.pitch_shift, variant]));
  let completed = 0;
  let running = 0;
  let queued = 0;
  let failed = 0;
  let notGenerated = 0;
  for (const pitch of pitches) {
    let variant = variantsByPitch.get(pitch);
    if (!variant && legacySinglePitchJob) {
      if (pitch === legacyPitch && job.status === "completed" && job.download_url) {
        variant = {
          pitch_shift: pitch,
          status: "completed",
          download_url: job.download_url,
          filename: legacyFilename,
        };
      } else if (pitch === legacyPitch && ["queued", "running"].includes(job.status)) {
        variant = { pitch_shift: pitch, status: "legacy_running" };
      } else if (pitch === legacyPitch && job.status === "failed") {
        variant = { pitch_shift: pitch, status: "failed", error: job.error };
      } else {
        variant = { pitch_shift: pitch, status: "not_generated" };
      }
    }
    if (!variant) {
      variant = {
        pitch_shift: pitch,
        status: job ? "queued" : "waiting",
        error: job && job.status === "failed" ? job.error : "",
      };
    }
    const entry = pitchOutputCards.get(pitch);
    const status = variant.status || "queued";
    if (status === "completed" && variant.download_url) completed += 1;
    else if (status === "running" || status === "legacy_running") running += 1;
    else if (status === "failed") failed += 1;
    else if (status === "not_generated") notGenerated += 1;
    else if (job) queued += 1;
    const signature = [status, variant.download_url || "", variant.filename || "", variant.error || ""].join("|");
    if (entry.signature === signature) continue;
    entry.signature = signature;
    entry.card._jobId = jobId;
    entry.card._variant = variant;
    entry.status.className = "pitch-output-status";
    entry.status.title = variant.error || "";
    if (status === "completed" && variant.download_url) {
      entry.status.textContent = "已完成";
      entry.status.classList.add("is-completed");
      entry.preview.hidden = Boolean(entry.audio.getAttribute("src"));
      entry.preview.classList.toggle("hidden", entry.preview.hidden);
      entry.preview.disabled = false;
      entry.preview.textContent = "加载试听";
      entry.download.textContent = "下载 " + pitchLabel(pitch) + " 半音";
      entry.download.hidden = false;
      entry.download.classList.remove("hidden");
    } else {
      entry.audio.hidden = true;
      entry.preview.hidden = true;
      entry.preview.classList.add("hidden");
      entry.download.hidden = true;
      entry.download.classList.add("hidden");
      if (status === "failed") {
        entry.status.textContent = "生成失败";
        entry.status.classList.add("is-failed");
      } else if (status === "not_generated") {
        entry.status.textContent = "本次未生成";
        entry.status.classList.add("is-warning");
      } else if (status === "running" || status === "legacy_running") {
        entry.status.textContent = status === "legacy_running" ? "单版本任务处理中" : "合成中…";
        entry.status.classList.add("is-running");
      } else if (job) {
        entry.status.textContent = "排队中";
        entry.status.classList.add("is-waiting");
      } else {
        entry.status.textContent = "待生成";
        entry.status.classList.add("is-waiting");
      }
    }
  }
  const archiveButton = $("downloadAllPitches");
  archiveButton.classList.toggle("hidden", !job?.pitch_archive_url);
  archiveButton.disabled = !job?.pitch_archive_url;
  archiveButton.textContent = "下载全部 " + completed + " 个已完成版本（ZIP）";
  archiveButton.onclick = async () => {
    if (!job?.pitch_archive_url) return;
    const filename = "cover_" + job.id.slice(0, 8) + "_" + completed + "_pitches.zip";
    archiveButton.disabled = true;
    try {
      // On Chromium stream directly to a chosen file, avoiding multi-GB WAV blobs.
      let handle = null;
      if (window.showSaveFilePicker && window.isSecureContext) {
        try {
          handle = await window.showSaveFilePicker({ suggestedName: filename });
        } catch (error) {
          if (error.name === "AbortError") return;
          if (error.name !== "SecurityError" && error.name !== "NotSupportedError") throw error;
        }
      }
      const response = await apiFetch(job.pitch_archive_url);
      if (!response.ok) throw new Error("合集下载失败（HTTP " + response.status + "）");
      if (handle && response.body) {
        const output = await handle.createWritable();
        await response.body.pipeTo(output);
      } else {
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement("a");
        link.href = url;
        link.download = filename;
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 60000);
      }
    } catch (error) {
      alert(error.message);
    } finally {
      archiveButton.disabled = false;
    }
  };
  const total = pitches.length;
  $("pitchBatchTitle").textContent = total ? "音高版本 · " + total + " 个" : "音高版本";
  $("pitchTotalBadge").textContent = total + " TRACKS";
  if (!job) {
    $("pitchBatchSummary").textContent = total
      ? "本次将生成 " + total + " 个版本：" + pitches.map(pitchLabel).join("、") +
        "。提交歌曲后，每个版本完成即可试听和下载。"
      : "还没有勾选音高。请在上方选择要生成的半音。";
  } else if (legacySinglePitchJob) {
    $("pitchBatchSummary").textContent =
      "后端没有返回音高批次数据：本次主成品 " +
      (completed ? "已生成 " + pitchLabel(legacyPitch) + " 半音版本" : "尚未完成") +
      "。更新 GPU 服务后需重新合成。";
  } else {
    $("pitchBatchSummary").textContent =
      "已完成 " + completed + "/" + total + "；合成中 " + running + " 个，排队 " + queued + " 个" +
      (failed ? "，失败 " + failed + " 个（可查看任务日志）" : "") +
      "。下载文件名包含音高标记，例如 pitch-1st、pitch+1st、pitch0st。";
  }
}
renderPitchOutputs(null);
async function renderJobArtifacts(job) {
  const panel = $("artifactPanel");
  const list = $("artifactList");
  const entries = Object.entries(job.artifacts || {});
  if (!entries.length) {
    panel.classList.add("hidden");
    return;
  }
  const signature = job.id + ":" + entries.map(([name]) => name).sort().join(",");
  if (panel.dataset.signature === signature) return;
  panel.dataset.signature = signature;
  list.innerHTML = "";
  panel.classList.remove("hidden");

  const labels = {
    source_vocal: "分离后原始人声（RVC 输入）",
    converted_vocal: "RVC 原版转换人声（音色后处理前）",
    styled_vocal: "音色调节后人声（未混伴奏）",
    instrumental: "分离出的伴奏",
  };
  for (const [name, path] of entries) {
    try {
      const cacheKey = job.id + ":" + name;
      let objectUrl = artifactObjectUrls[cacheKey];
      if (!objectUrl) {
        const response = await apiFetch(path);
        if (!response.ok) continue;
        objectUrl = URL.createObjectURL(await response.blob());
        artifactObjectUrls[cacheKey] = objectUrl;
      }
      const card = document.createElement("div");
      card.className = "artifact-card";
      const title = document.createElement("b");
      title.textContent = labels[name] || name;
      const audio = document.createElement("audio");
      audio.controls = true;
      audio.preload = "none";
      audio.src = objectUrl;
      const download = document.createElement("a");
      download.href = objectUrl;
      download.download = (job.filename || "cover") + "_" + name + ".wav";
      download.textContent = "下载 WAV";
      card.append(title, audio, download);
      list.appendChild(card);
    } catch (error) {
      console.warn("Unable to load diagnostic audio:", name, error);
    }
  }
  if (!list.childElementCount) panel.classList.add("hidden");
}

async function renderJob(job) {
  $("progressMessage").textContent = job.message || "正在处理";
  $("progressPercent").textContent = (job.progress || 0) + "%";
  $("progressBar").style.width = (job.progress || 0) + "%";
  $("jobLogs").textContent = (job.logs || []).join("\n") || "等待任务日志…";
  renderPitchOutputs(job);
  await renderJobArtifacts(job);
  const isVideoJob = job.source_type === "video";
  const stages = isVideoJob
    ? ["extracting", "separating", "converting", "mixing"]
    : ["separating", "converting", "mixing"];
  const order = isVideoJob
    ? { queued: -1, preparing: -1, extracting: 0, separating: 1, converting: 2, mixing: 3, exporting: 3, completed: 4, failed: -1 }
    : { queued: -1, preparing: -1, separating: 0, converting: 1, mixing: 2, exporting: 2, completed: 3, failed: -1 };
  const current = order[job.stage] === undefined ? -1 : order[job.stage];
  document.querySelectorAll(".pipeline-steps span").forEach((node) => {
    const index = stages.indexOf(node.dataset.stage);
    node.classList.toggle("hidden", index < 0);
    node.classList.toggle("active", index === current && job.status !== "completed");
    node.classList.toggle("done", index >= 0 && (job.status === "completed" || index < current));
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
    const variants = job.pitch_variants || [];
    const primaryVariant = variants.find((variant) => variant.pitch_shift === job.primary_pitch)
      || variants.find((variant) => variant.pitch_shift === 0 && variant.status === "completed")
      || variants.find((variant) => variant.status === "completed");
    const primaryUrl = (primaryVariant && primaryVariant.download_url) || job.download_url;
    const audioResponse = await apiFetch(primaryUrl);
    if (!audioResponse.ok) throw new Error("成品下载失败，请检查服务器连接。");
    const audioBlob = await audioResponse.blob();
    const primaryPitch = primaryVariant ? primaryVariant.pitch_shift : (job.primary_pitch || 0);
    $("makeMVBtn").disabled = false;
    const attachCover = () => window.dispatchEvent(new CustomEvent("cahngge:cover-ready", {detail:audioBlob}));
    attachCover();
    $("makeMVBtn").onclick = () => { attachCover(); document.getElementById("videoStudio").scrollIntoView({behavior:"smooth"}); };
    if (resultObjectUrl) URL.revokeObjectURL(resultObjectUrl);
    resultObjectUrl = URL.createObjectURL(audioBlob);
    $("resultAudio").src = resultObjectUrl;
    $("downloadBtn").href = resultObjectUrl;
    $("downloadBtn").download = (primaryVariant && primaryVariant.filename)
      || ("若叶睦翻唱_pitch" + pitchLabel(primaryPitch) + "st." + (job.output_format || "mp3"));
    $("downloadBtn").innerHTML = "下载 " + pitchLabel(primaryPitch) + " 半音版本 <span>↓</span>";
    $("savedOutputPath").textContent = "服务器保存位置：工作区 / " + (job.saved_path || selectedOutputPath);
    $("pitchBatchPanel").scrollIntoView({ behavior: "smooth", block: "start" });
    $("convertBtn").disabled = false;
    resetConvertButton();
  }
}
async function pollJob(jobId) {
  try {
    const response = await apiFetch("/api/jobs/" + encodeURIComponent(jobId));
    const job = await response.json();
    if (!response.ok) throw new Error(job.detail || "无法获取任务状态");
    await renderJob(job);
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
  if (!serverConnected || !sourceFile || !profileReady) return;
  if (!pitchSelection.size) {
    alert("请先在上方勾选要生成的音高。");
    return;
  }
  const button = $("convertBtn");
  button.disabled = true;
  button.innerHTML = "<span>♫</span> 正在上传歌曲…";
  const body = new FormData();
  body.append("file", sourceFile);
  body.append("profile_id", "wakaba-mutsumi");
  body.append("source_is_vocal", $("vocalOnly").checked ? "true" : "false");
  body.append("output_vocal_only", $("outputVocalOnly").checked ? "true" : "false");
  if (profileEngine === "rvc") {
    const fields = ["formant_scale", "brightness_db", "warmth_db", "index_rate", "protect", "rms_mix_rate"];
    styleControls.forEach(([id], i) => body.append(fields[i], $(id).value));
    body.append("f0_method", $("f0Method").value);
    body.append("artifact_guard", $("artifactGuard").checked ? "true" : "false");
  }
  body.append("diffusion_steps", $("stepsRange").value);
  body.append("output_format", document.querySelector('input[name="format"]:checked').value);
  body.append("output_dir", selectedOutputPath);
  body.append("pitches", sortedPitchSelection().join(","));
  body.append("rights_confirmed", "true");
  try {
    const response = await apiFetch("/api/convert", { method: "POST", body });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "任务提交失败");
    activeJobId = data.job_id;
    $("artifactPanel").classList.add("hidden");
    $("artifactPanel").dataset.signature = "";
    $("artifactList").innerHTML = "";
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

// 页面加载时自动连接一次；失败则保持手动入口，不打断页面。
let autoConnectTried = false;
async function autoConnectSsh() {
  if (autoConnectTried) return;
  autoConnectTried = true;
  const host = $("sshHostInput").value.trim();
  const username = $("sshUsernameInput").value.trim();
  if (!host || !username) return;
  setMessage($("sshConnectionMessage"), "未检测到连接，正在自动连接服务器…", false);
  try {
    const response = await fetch("/local/ssh/connect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        host,
        port: Number($("sshPortInput").value || 22),
        username,
        password: "",                       // 留空 → 后端用凭据库里的密码
        key_path: $("sshKeyPathInput").value.trim(),
        deploy_root: $("sshDeployRootInput").value.trim()
      })
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error(data.detail || ("HTTP " + response.status));
    serverBaseUrl = window.location.origin;
    deployAgentToken = data.deploy_token;
    $("serverUrlInput").value = serverBaseUrl;
    $("deployAgentTokenInput").value = deployAgentToken;
    if (data.last_target_dir) deployTargetPath = data.last_target_dir;
    $("disconnectSshBtn").disabled = false;
    setMessage($("sshConnectionMessage"), "已自动连接：" + data.username + "@" + data.host + ":" + data.port, false);
    await testDeployAgentConnection();
    await restoreAppConnection();
  } catch (error) {
    setMessage($("sshConnectionMessage"), "自动连接未成功（" + error.message + "），请手动填写密码后点「SSH 连接并准备部署」。", true);
  }
}
async function connectSshServer() {
  const button = $("connectSshBtn");
  const payload = {
    host: $("sshHostInput").value.trim(),
    port: Number($("sshPortInput").value || 22),
    username: $("sshUsernameInput").value.trim(),
    password: $("sshPasswordInput").value,
    key_path: $("sshKeyPathInput").value.trim(),
    deploy_root: $("sshDeployRootInput").value.trim()
  };
  if (!payload.host || !payload.username) {
    setMessage($("sshConnectionMessage"), "请填写服务器地址和 SSH 用户名。", true);
    return;
  }
  button.disabled = true;
  button.textContent = "正在 SSH 登录并准备服务器…";
  setMessage($("sshConnectionMessage"), "正在建立 SSH 连接、上传受限部署程序并创建本机隧道。首次准备可能需要几十秒。", false);
  try {
    const response = await fetch("/local/ssh/connect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.detail || ("本机 SSH 控制程序返回 HTTP " + response.status));
    }
    serverBaseUrl = window.location.origin;
    deployAgentToken = data.deploy_token;
    $("serverUrlInput").value = serverBaseUrl;
    $("deployAgentTokenInput").value = deployAgentToken;
    $("sshPasswordInput").value = "";
    localStorage.setItem("cahngge.ssh.host", payload.host);
    localStorage.setItem("cahngge.ssh.port", String(payload.port));
    localStorage.setItem("cahngge.ssh.username", payload.username);
    localStorage.setItem("cahngge.ssh.root", payload.deploy_root);
    if (data.last_target_dir) {
      deployTargetPath = data.last_target_dir;
    } else if (!localStorage.getItem(DEPLOY_PATH_KEY)) {
      deployTargetPath = payload.deploy_root.replace(/\/+$/, "") + "/cahngge";
    }
    await testDeployAgentConnection();
    $("disconnectSshBtn").disabled = false;
    setMessage(
      $("sshConnectionMessage"),
      "SSH 已连接：" + payload.username + "@" + payload.host + ":" + payload.port
        + " · " + (data.gpu_devices || []).length + " 张 GPU · 默认 GPU " + data.default_gpu_id,
      false
    );
  } catch (error) {
    setMessage($("sshConnectionMessage"), error.message || "SSH 连接失败。", true);
    setDeployAgentUi(false, error.message || "SSH 连接失败。");
  } finally {
    button.disabled = false;
    button.textContent = "SSH 连接并准备部署";
  }
}
async function disconnectSshServer() {
  const button = $("disconnectSshBtn");
  button.disabled = true;
  try {
    await fetch("/local/ssh/disconnect", { method: "POST" });
  } catch {}
  serverConnected = false;
  profileReady = false;
  profileEngine = null;
  serverToken = "";
  deployAgentToken = "";
  sessionStorage.removeItem(SERVER_TOKEN_SESSION_KEY);
  sessionStorage.removeItem(DEPLOY_TOKEN_SESSION_KEY);
  updateServerConnectionUi(false, "SSH 已断开");
  setDeployAgentUi(false, "SSH 隧道已断开。服务器上的翻唱服务仍会继续运行。");
  setHealth(false, "请重新连接 SSH 服务器");
  $("remoteFolderSection").classList.add("hidden");
  $("disconnectSshBtn").disabled = true;
  updateConvertButton();
}
async function restoreAppConnection() {
  // SSH 隧道恢复后，从部署代理读出翻唱 API 密钥，自动恢复连接。
  // 否则刷新页面后 serverConnected 一直是 false，"开始生成"按钮会永远灰着。
  if (!deployAgentConnected || !serverBaseUrl) return;
  try {
    const response = await deployFetch("/health");
    if (!response.ok) return;
    const data = await response.json();
    const token = data.api_token;
    if (!token) return;
    serverToken = token;
    sessionStorage.setItem(SERVER_TOKEN_SESSION_KEY, token);
    updateServerConnectionUi(true, "GPU 服务器已连接");
    $("remoteFolderSection").classList.remove("hidden");
    try {
      await browseRemoteFolders(selectedOutputPath);
    } catch {
      selectedOutputPath = "outputs";
      await browseRemoteFolders("outputs");
    }
    updateOutputFolderLabel();
    await refreshHealth();
    await refreshProfile();
  } catch (error) {
    // 自动恢复失败时保持手动连接入口可用，不打断页面。
  }
}
async function initializeServerSettings() {
  initializeDeploySettings();
  updateOutputFolderLabel();
  updateServerConnectionUi(false, "连接 GPU 服务器");
  setHealth(false, "请先通过 SSH 连接 GPU 服务器");
  try {
    const response = await fetch("/local/status");
    const status = await response.json();
    if (!status.connected) {
      serverToken = "";
      deployAgentToken = "";
      sessionStorage.removeItem(SERVER_TOKEN_SESSION_KEY);
      sessionStorage.removeItem(DEPLOY_TOKEN_SESSION_KEY);
      setDeployAgentUi(false, "等待 SSH 连接");
      // 未连接时自动尝试一次（后端会回退到凭据库中已保存的密码）。
      autoConnectSsh();
      return;
    }
    serverBaseUrl = window.location.origin;
    deployAgentToken = status.deploy_token || "";
    $("serverUrlInput").value = serverBaseUrl;
    $("deployAgentTokenInput").value = deployAgentToken;
    $("sshHostInput").value = status.host || $("sshHostInput").value;
    $("sshPortInput").value = status.port || $("sshPortInput").value;
    $("sshUsernameInput").value = status.username || $("sshUsernameInput").value;
    $("sshDeployRootInput").value = status.deploy_root || $("sshDeployRootInput").value;
    if (status.last_target_dir) deployTargetPath = status.last_target_dir;
    await testDeployAgentConnection();
    $("disconnectSshBtn").disabled = false;
    setMessage($("sshConnectionMessage"), "已恢复本机 SSH 隧道：" + status.username + "@" + status.host + ":" + status.port, false);
    await restoreAppConnection();
  } catch (error) {
    setDeployAgentUi(false, error.message || "本机 SSH 会话不可用，请重新连接。");
  }
}
initializeServerSettings();
setInterval(refreshHealth, 30000);
