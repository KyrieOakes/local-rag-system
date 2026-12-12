import { useEffect, useState } from "react";
import Icon from "./Icon";

export default function CopyButton({ text, label = "复制回答", showLabel = false }) {
  const [result, setResult] = useState("");
  useEffect(() => {
    if (!result) return;
    const timeout = setTimeout(() => setResult(""), 1800);
    return () => clearTimeout(timeout);
  }, [result]);

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setResult("已复制");
    } catch {
      setResult("请手动复制");
    }
  }

  return (
    <button type="button" className="copy" title={label} aria-label={label} onClick={copy}>
      <Icon name={result === "已复制" ? "check" : "copy"} size={16}/>
      <span role="status">{result || (showLabel ? label : "")}</span>
    </button>
  );
}
