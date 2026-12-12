import { createPortal } from "react-dom";
import { useState } from "react";
import Icon from "../components/Icon";
import { Dialog, SearchField } from "../components/Dialog";
import { matchTopic, modes, openBrief } from "./brief";
import { matchingGroups } from "./catalogue";

export default function BriefSuggestion({ mode, groups, text }) {
  const [show, setShow] = useState(false);
  const [search, setSearch] = useState("");
  const target = matchTopic(groups, text);
  function go(id) {
    setShow(false);
    openBrief(id, mode);
  }
  const choices = show ? matchingGroups(groups, "", search) : [];
  return <>
    <button className="draft-hint" type="button" onClick={() => target ? go(target.id) : setShow(true)}>
      <Icon name="write" size={16}/>
      <span>{target ? "为「" + target.name + "」准备" + modes[mode].title : "选择资料，准备" + modes[mode].title}</span>
      <Icon name="right" size={13}/>
    </button>
    {show && createPortal(<Dialog title={"准备" + modes[mode].title} className="brief-picker" onClose={() => setShow(false)}>
      <p>先选一组资料。原问题会留在聊天输入框里。</p>
      <SearchField label="搜索主题、文件或关键词" value={search} onChange={setSearch}
        onSubmit={() => { if (choices.length === 1) go(choices[0].id); }}/>
      <div className="sheet-scroll">{choices.map(item => <button type="button" key={item.id} onClick={() => go(item.id)}>
        <span>{item.name}</span><small>{item.documents.length} 份资料</small><Icon name="right" size={14}/>
      </button>)}{!choices.length && <p>未找到匹配的资料。</p>}</div>
    </Dialog>, document.body)}
  </>;
}
