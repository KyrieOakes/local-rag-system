import { test } from "node:test";
import assert from "node:assert/strict";
import { serviceHealth, validChatModels } from "../src/serviceHealth.js";

const cloud = { provider: "cloud" };
const local = { provider: "local" };
const offline = { status: "unavailable", reason: "connection_refused" };

test("服务返回 HTML、选项缺失或云端被标成本机时拒绝沿用配置", () => {
  const a = { provider: "local", model: "a", remote: false, issue: null };
  const b = { provider: "cloud", model: "b", remote: true, issue: "需要密钥" };
  assert.equal(validChatModels({ default: "local", options: [a, b] }), true);
  for (const data of ["<html>", null, {}, { default: "local", options: [b] },
    { default: "cloud", options: [a, { ...b, remote: false }] }]) {
    assert.equal(validChatModels(data), false);
  }
});

test("Embedding 端口未开启时使用配置端口，说明加载模型后还需启动服务", () => {
  const result = serviceHealth("embedding", { ...offline, port: 4321 }, cloud);
  assert.equal(result.status, "未接入");
  assert.match(result.hint, /4321.*LM Studio.*启动.*API/);
  assert.doesNotMatch(result.hint, /1234|云端/);
});

test("模型列表缺项、认证失败和接口返回异常有不同的排查方法", () => {
  const missing = { ...offline, reason: "model_missing" };
  assert.match(serviceHealth("embedding", missing, local).hint, /服务已连接.*EMBEDDING_MODEL/);
  assert.match(serviceHealth("llm", missing, cloud).hint, /CLOUD_LLM_MODEL/);
  assert.match(serviceHealth("llm", { reason: "unauthorized" }, cloud).hint, /CLOUD_LLM_API_KEY/);
  assert.match(serviceHealth("llm", { reason: "wrong_endpoint" }, local).hint, /LLM_BASE_URL/);
  assert.equal(serviceHealth("llm", { reason: "timeout" }, local).status, "连接超时");
});

test("本地、远程回答模型和 Qdrant 的连接错误分别提示，不展示上游异常", () => {
  assert.match(serviceHealth("llm", { ...offline, port: 8000 }, local).hint, /8000.*Splash/);
  assert.match(serviceHealth("qdrant", { ...offline, port: 6333 }, local).hint, /Qdrant.*6333/);
  const remote = serviceHealth("llm", { ...offline, error: "private" }, cloud);
  assert.match(remote.hint, /CLOUD_LLM_BASE_URL/);
  assert.doesNotMatch(remote.hint, /private|LM Studio|Splash/);
});

test("检查中、缺少配置和已接入不会混淆", () => {
  assert.equal(serviceHealth("llm", undefined, null).led, "checking");
  assert.equal(serviceHealth("llm", { status: "ok" }, cloud).led, "online");
  const result = serviceHealth("llm", { reason: "not_configured" }, { ...cloud, issue: "请设置密钥" });
  assert.equal(result.hint, "请设置密钥");
  assert.equal(result.led, "offline");
});
