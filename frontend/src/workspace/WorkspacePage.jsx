import { lazy, Suspense, useState } from "react";
import Icon from "../components/Icon";
import { IconButton, SearchField } from "../components/Dialog";
import { icons, kinds, matchingGroups, openGroup } from "./catalogue";
import "./workspace.css";

const DocumentPreview = lazy(() => import("../components/DocumentPreview"));
const demo = import.meta.env.VITE_WORKSPACE_DEMO === "true";

function Cover({ group, index = 0 }) {
  return <span className={"ws-cover tone-" + index % 4}>
    <Icon name={icons[group.kind]} size={22}/>
  </span>;
}

function Topics({ terms }) {
  return <span className="ws-topics">{terms.slice(0, 3).map(term => <span key={term}>{term}</span>)}</span>;
}

function Collections({ groups, onUpload }) {
  const [kind, setKind] = useState("");
  const [query, setQuery] = useState("");
  const matches = matchingGroups(groups, kind, query);
  const docs = groups.reduce((n, g) => n + g.documents.length, 0);
  const types = Object.keys(kinds).filter(k => groups.some(group => group.kind === k));
  return (
    <div className="ws-inner">
      <div className="ws-heading">
        <div>
          <h1>工作台</h1>
          <p>{docs} 份资料 · {groups.length} 个主题{demo ? " · 独立演示库" : ""}</p>
        </div>
        <button className="ws-primary" onClick={onUpload}><Icon name="plus" size={17}/>添加资料</button>
      </div>
      {!!groups.length && <div className="ws-toolbar">
        {types.length > 1 ? <div className="ws-options" role="group" aria-label="资料类型">
          {["", ...types].map(k => <button key={k} aria-pressed={kind === k}
            onClick={() => setKind(k)}>{kinds[k] || "全部"}</button>)}
        </div> : <h2>{kinds[types[0]]} · {matches.length}</h2>}
        <SearchField label="搜索主题、文件或关键词" value={query} onChange={setQuery}/>
      </div>}
      {!groups.length ? <div className="ws-blank">
        <Icon name="folder" size={36}/><h2>从一个文件夹开始</h2>
        <p>上传项目资料后，可以在这里一起查看相关文档。</p>
      </div> : !matches.length ? <div className="ws-blank"><p>没找到匹配的资料。</p>
        <button className="ws-link" onClick={() => { setKind(""); setQuery(""); }}>清除筛选</button>
      </div> :
        <div className="ws-grid">
          {matches.map((group, index) => (
            <button className="ws-card ws-collection" key={group.id} onClick={() => openGroup(group.id)}>
              <span className="ws-card-top"><Cover group={group} index={index}/>
                <span>{group.documents.length} 份资料</span><Icon name="right" size={16}/></span>
              <strong>{group.name}</strong>
              <span className="ws-sample">{group.excerpt || group.documents[0].source}</span>
              <Topics terms={group.topics}/>
            </button>
          ))}
        </div>}
      {!!groups.length && <p className="ws-foot">按项目文件夹、会议或单份文件整理。卡片展示原文节选，关键词可用于查找相关资料。</p>}
    </div>
  );
}

function Materials({ group, groups, onOpen, onAsk }) {
  const related = groups.filter(g => group.related.includes(g.id));
  return <div className="ws-stack">
    <section className="ws-card ws-panel">
      <h2>原始资料 <span>{group.documents.length}</span></h2>
      {group.documents.map(doc =>
        <button className="ws-row" key={doc.document_id} onClick={() => onOpen(doc)}>
          <Icon name="file" size={18}/>
          <span>{doc.source.split("/").at(-1)}{doc.problem && <small>{doc.problem}</small>}</span>
          <Icon name="right" size={15}/>
        </button>)}
    </section>
    {group.question && <section className="ws-card ws-panel">
      <h2>可以这样问</h2>
      <button className="ws-row" onClick={() => onAsk(group.question)}>
        <Icon name="spark" size={18}/><span>{group.question}</span><Icon name="diagonal" size={16}/>
      </button>
    </section>}
    {related.length > 0 && <section className="ws-card ws-panel">
      <h2>相关主题</h2>
      {related.map(g => <button key={g.id} className="ws-row" onClick={() => openGroup(g.id)}>
        <Icon name={icons[g.kind]} size={18}/><span>{g.name}<small>也提到{group.topics.filter(t => g.topics.includes(t)).join("、")}</small></span>
        <Icon name="right" size={15}/>
      </button>)}
    </section>}
  </div>;
}

function Group({ group, groups, onAsk }) {
  const [preview, setPreview] = useState(null);
  return <div className="ws-inner">
    <div className="ws-heading">
      <div><h1>{group.name}</h1><Topics terms={group.topics}/></div>
    </div>
    <Materials group={group} groups={groups} onOpen={setPreview} onAsk={onAsk}/>
    {preview && <Suspense fallback={<p role="status">正在打开原文…</p>}>
      <DocumentPreview document={preview} onClose={() => setPreview(null)}/>
    </Suspense>}
  </div>;
}

export default function WorkspacePage({ sideButton, themeButton, onBack, onAsk, onUpload, onRefresh,
  catalogue, groupId }) {
  const group = catalogue.groups?.find(item => item.id === groupId);
  return <>
    <header className="topbar">
      {sideButton}
      {groupId && <button className="ws-link" onClick={() => openGroup()}><Icon name="left" size={16}/>全部主题</button>}
      <div className="ws-spacer"/>
      <IconButton name="restart" label="刷新工作台" onClick={onRefresh} disabled={catalogue.loading}/>
      {themeButton}
      <button className="back-chat" aria-label="返回对话" onClick={onBack}><Icon name="left" size={15}/>返回对话</button>
    </header>
    <div className="ws-scroll" key={groupId || "all"}>
      {catalogue.loading ? <div role="status" className="ws-blank">正在整理资料…</div> :
        catalogue.error ? <div className="ws-blank" role="alert">无法打开工作台，请检查后端服务。
          <button className="ws-link" onClick={onRefresh}>重试</button></div> :
          group ? <Group key={group.revision} group={group} groups={catalogue.groups} onAsk={onAsk}/> :
            groupId ? <div className="ws-blank">这组资料已更新或移除。
              <button className="ws-link" onClick={() => openGroup()}>查看全部主题</button></div> :
              <Collections groups={catalogue.groups} onUpload={onUpload}/>}
    </div>
  </>;
}
