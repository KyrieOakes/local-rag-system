import { useEffect, useState } from "react";
import { checkReadiness } from "../api";
import { serviceHealth } from "../serviceHealth";
import { Dialog } from "./Dialog";
import Icon from "./Icon";

export default function Settings({ onClose, theme, onTheme, model, modelError, setHealth, onRetry }) {
  const [details, setDetails] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const provider = model?.provider;
  const id = model?.model;
  useEffect(() => {
    if (!provider || modelError) return;
    const controller = new AbortController();
    const { signal } = controller;
    // Allow StrictMode cleanup to cancel the initial probe before dispatch.
    const timer = setTimeout(() => checkReadiness(provider, signal).then(report => {
      if (signal.aborted) return;
      if (!report.dependencies) throw new Error("Invalid readiness report");
      setDetails(report.dependencies);
      setHealth({ provider, model: id, status: report.status === "ready" ? "online" : "partial" });
    }).catch(() => {
      if (signal.aborted) return;
      setDetails({ error: "无法完成检查，请确认后端服务正在运行，再试一次。" });
      setHealth({ provider, model: id, status: "offline" });
    }), 0);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [provider, id, modelError, setHealth, attempt]);
  const failure = modelError || details?.error;
  const rows = [
    ["llm", !model ? "回答模型" : provider === "cloud" ? "云端回答模型" : model.remote ? "远程回答模型" : "本地回答模型"],
    ["embedding", "Embedding 模型"],
    ["qdrant", "Qdrant 向量数据库"],
  ];
  return (
    <Dialog title="服务与外观" onClose={onClose} className="settings">
      <h3>外观</h3>
      <div className="segments">
        {[["light", "浅色"], ["dark", "深色"], ["auto", "跟随系统"]].map(([key, name]) =>
          <button key={key} aria-pressed={theme === key} onClick={() => onTheme(key)}>{name}</button>)}
      </div>
      <div className="service-header"><h3>服务状态</h3>
        <button className="recheck" type="button" onClick={() => {
          setDetails(null);
          setAttempt(n => n + 1);
          onRetry();
        }} disabled={!details && !failure}><Icon name="restart" size={15}/>重新检查</button>
      </div>
      <div className="sheet-scroll" aria-live="polite">
        {failure ? <p role="alert">{failure}</p> : rows.map(([key, label]) => {
          const item = details?.[key];
          const { status, led, hint } = serviceHealth(key, item, model);
          const description = [item?.model || (key === "llm" && id), item?.port && "端口 " + item.port].filter(Boolean);
          return <div className="service-row" key={key}>
            <div className="dependency">{label}
              <span><span className={`led ${led}`}/>{status}</span>
            </div>
            {!!description.length && <small>{description.join(" · ")}</small>}
            {hint && <p>{hint}</p>}
          </div>;
        })}
      </div>
    </Dialog>
  );
}
