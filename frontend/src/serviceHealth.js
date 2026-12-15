export function validChatModels(data) {
  const providers = ["local", "cloud"];
  if (!providers.includes(data?.default) || !Array.isArray(data.options) || data.options.length !== 2) return false;
  return providers.every(provider => {
    const option = data.options.find(item => item?.provider === provider);
    return typeof option?.model === "string" && typeof option.remote === "boolean"
      && (provider !== "cloud" || option.remote)
      && (option.issue === null || typeof option.issue === "string");
  });
}

// Only render known reasons. Raw exceptions and upstream responses can contain secrets.
export function serviceHealth(key, item, model) {
  if (!item) return { status: "检查中", led: "checking" };
  if (item.status === "ok") return { status: "已接入", led: "online" };
  const embedding = key === "embedding";
  const cloud = key === "llm" && model.provider === "cloud";
  const prefix = embedding ? "EMBEDDING" : cloud ? "CLOUD_LLM" : "LLM";
  const port = item.port ? `端口 ${item.port}` : "";
  const failed = (status, hint) => ({ status, hint, led: "offline" });
  if (key === "qdrant") {
    return failed("未连接", `请确认 Qdrant 已运行${port ? "，并检查" + port : ""}。使用 Docker 时，请检查容器状态和端口映射。`);
  }
  switch (item.reason) {
    case "not_configured":
      return failed("未配置", model.issue || "请检查 .env 中的回答模型配置，然后重启后端。");
    case "model_missing":
      return failed("未找到模型", `服务已连接，但模型列表里没有这个 ID。请确认已加载对应模型，并核对 .env 中的 ${prefix}_MODEL。`);
    case "unauthorized":
      return failed("认证失败", `服务拒绝了访问。请核对 .env 中的 ${prefix}_API_KEY 和模型访问权限。`);
    case "timeout":
      return failed("连接超时", "服务没有及时响应。请检查网络或服务负载，稍后重新检查。");
    case "rate_limited":
      return failed("请求受限", "服务限制了请求频率，请稍后重新检查。");
    case "wrong_endpoint":
    case "invalid_response":
      return failed("接口异常", `没有收到有效的模型列表。请核对 ${prefix}_BASE_URL，确认该地址下的 /models 接口可用。`);
    case "http_error":
      return failed("服务异常", "模型服务返回错误，请检查服务状态和日志。");
    default:
      if (port && (embedding || item.port === 1234)) {
        return failed("未接入", `连不上${port}。使用 LM Studio 时，加载模型后还要在 Developer 页面启动本地 API 服务，确认端口为 ${item.port}。`);
      }
      if (port && !cloud) {
        const service = item.port === 8000 ? "Splash 等本地模型服务" : "本地模型的 API 服务";
        return failed("未接入", `连不上${port}。请启动${service}，确认服务端口与 LLM_BASE_URL 一致。`);
      }
      return failed("未接入", `无法连接模型服务，请检查网络和 .env 中的 ${prefix}_BASE_URL。`);
  }
}
