import { useContext, useEffect, useState } from "react";
import { ReadingContext } from "../components/readingContext";
import Icon from "../components/Icon";
import { workspaceRequest } from "../api";
import { suggestions } from "./catalogue";
import "./discovery.css";

function Questions({ data, onSelect, onWorkspace, editing }) {
  const { provider, remote } = useContext(ReadingContext);
  const [page, setPage] = useState(0);
  const [response, setResponse] = useState(null);
  const [held, setHeld] = useState(false);
  const keys = suggestions(data.groups, page).map(g => g.id).join(",");
  const revision = data.revision;
  const skip = !provider || remote || editing || !keys || response?.keys === keys;
  useEffect(() => {
    if (skip) return;
    const controller = new AbortController();
    const { signal } = controller;
    const timer = setTimeout(() => {
      workspaceRequest("ideas", { revision, groups: keys.split(","), provider }, signal)
        .then(body => { if (!signal.aborted) setResponse({ keys, ...body }); })
        .catch(() => { /* The local catalogue stays usable. */ });
    }, 1300);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [keys, revision, skip, provider]);

  const current = response?.keys === keys ? response.ideas : {};
  const [frozen, setFrozen] = useState(null);
  const visible = held && frozen ? frozen : current;
  function freeze() { setFrozen(current); setHeld(true); }
  function resume() { setHeld(false); }
  const tiles = suggestions(data.groups, page, visible);
  return (
    <section className="discovery" aria-label="根据资料推荐的问题">
      <div className="discovery-line">
        <button onClick={onWorkspace}><Icon name="desk" size={15}/>工作台 · {data.groups.length} 组资料<Icon name="right" size={13}/></button>
        <div>
          {Object.keys(visible).length > 0 && <small>本机 AI 推荐</small>}
          {data.groups.filter(g => g.question).length > 3 &&
            <button onClick={() => { resume(); setPage(n => n + 1); }}><Icon name="restart" size={14}/>换一组</button>}
        </div>
      </div>
      {tiles.length > 0 && <div className="suggestions" onPointerEnter={freeze} onPointerLeave={resume}
        onFocus={freeze} onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) resume(); }}>
        {tiles.map(({ id, topic, question }, i) => (
          <button type="button" key={id} onClick={() => onSelect(question)}>
            <span className="topic"><Icon name={["layers", "graph", "book"][i]} size={18}/>
              <span>{topic}</span><Icon name="diagonal" size={16}/></span>
            <span className="discovery-question">{question}</span>
          </button>
        ))}
      </div>}
    </section>
  );
}

export default function Discovery({ catalogue, onSelect, onWorkspace, onUpload, onRefresh, editing }) {
  if (catalogue.loading) return <div className="discovery-status" role="status">正在整理资料…</div>;
  if (catalogue.error) return <div className="discovery-status">
    暂时无法读取推荐<button onClick={onRefresh}>重新加载</button>
  </div>;
  if (!catalogue.groups.length) return <div className="discovery-status">
    <button onClick={onUpload}><Icon name="upload" size={16}/>添加第一份资料</button>
    上传后会根据原文推荐问题
  </div>;
  return <Questions key={catalogue.revision} data={catalogue} editing={editing}
    onSelect={onSelect} onWorkspace={onWorkspace}/>;
}
