export type RerankMode = 'off' | 'local' | 'cloud'

interface Props {
  mode: RerankMode
  disabled: boolean
  onChange: (mode: RerankMode) => void
}

export default function RerankChoice({ mode, disabled, onChange }: Props) {
  return <div className="rerank-choice">
    <label>本次精排
      <select aria-label="本次精排" value={mode} disabled={disabled}
        onChange={event => onChange(event.target.value as RerankMode)}>
        <option value="off">关闭</option>
        <option value="local">本地模型</option>
        <option value="cloud">云端 · 硅基流动</option>
      </select>
    </label>
    <small>{mode === 'cloud'
      ? '本次精排会将问题和候选原文发送至硅基流动，可能产生费用。'
      : mode === 'local'
        ? '使用本机精排服务。服务不可用时保留原排序。'
        : 'BM25 与向量检索均在本机完成。'}</small>
  </div>
}
