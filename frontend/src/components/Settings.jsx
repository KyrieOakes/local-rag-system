import { useEffect, useState } from "react";
import { checkReadiness, currentModel } from "../api";
import { Dialog, IconButton } from "./Dialog";

export default function Settings({ onClose, theme, onTheme, setStatus, setModel }) {
  const [details, setDetails] = useState(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    Promise.all([checkReadiness(), currentModel()]).then(([report, model]) => {
      if (!active) return;
      setModel(model);
      setDetails(report.dependencies);
      setStatus(report.status === "ready" ? "online" : "partial");
    }).catch(() => {
      if (active) {
        setDetails({});
        setModel(null);
        setStatus("offline");
      }
    });
    return () => { active = false; };
  }, [setStatus, setModel, attempt]);
  return (
    <Dialog title="服务与外观" onClose={onClose} className="settings">
      <h3>外观</h3>
      <div className="segments">
        {[["light", "浅色"], ["dark", "深色"], ["auto", "跟随系统"]].map(([key, name]) =>
          <button key={key} aria-pressed={theme === key} onClick={() => onTheme(key)}>{name}</button>)}
      </div>
      <div className="service-header"><h3>服务状态</h3>
        <IconButton name="restart" size={17} label="重新检查" onClick={() => { setDetails(null); setAttempt(n => n + 1); }} disabled={!details}/></div>
      {[["llm", "语言模型"], ["embedding", "嵌入模型"], ["qdrant", "向量数据库"]].map(([key, label]) => {
        const ready = details?.[key]?.status === "ok";
        return <div className="dependency" key={key}>{label}
          <span><span className={`led ${!details ? "checking" : ready ? "online" : "offline"}`}/>
            {!details ? "检查中" : ready ? "已就绪" : details[key] ? "未就绪" : "无法连接后端"}</span>
        </div>;
      })}
    </Dialog>
  );
}
