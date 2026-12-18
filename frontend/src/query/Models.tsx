import { useEffect, useState } from 'react'
import { getModels, type ModelRegistry, type Session } from '../shared/api'

export function useModels(session: Session | null, refresh: number) {
  const [registry, setRegistry] = useState<ModelRegistry | null>(null)
  const [loading, setLoading] = useState(true)
  const [choice, setChoice] = useState<ModelRegistry['models'][number]>()
  function choose(id: string) {
    setChoice(registry?.models.find(m => m.id === id && m.configured))
  }
  useEffect(() => {
    if (!session) {
      setRegistry(null)
      setChoice(undefined)
      return
    }
    const controller = new AbortController()
    setLoading(true)
    getModels(session, controller.signal).then(data => {
      if (!controller.signal.aborted) {
        setRegistry(data)
        // 保留本机选择，防止配置移除或编号改挂云端后把下一问送往默认云端。
        setChoice(current => {
          if (current?.local) return current
          const selected = data.models.find(m => m.id === current?.id && m.configured)
          return selected ?? data.models.find(m => m.id === data.default_id && m.local && m.configured)
        })
      }
    }).catch(() => {
      if (!controller.signal.aborted) setRegistry(null)
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false)
    })
    return () => controller.abort()
  }, [session, refresh])

  const selected = registry?.models.find(m => m.id === (choice?.id ?? registry.default_id))
  const blocked = !!choice?.local && !(selected?.configured && selected.local)
  const model = blocked ? undefined : selected
  return { registry, model, id: model?.configured ? model.id : undefined, loading, blocked, choose }
}

export type Models = ReturnType<typeof useModels>

export function modelNotice(models: Models, summary = false) {
  if (models.blocked) return '本机模型配置不可用，请重新选择模型或检查服务状态。'
  if (!models.loading && models.registry && !models.id && !models.registry.default_configured) {
    return summary ? '未选可用模型，总结时仅在本机逐份摘录原文。'
      : '未选可用模型，仅在本机检索并摘录原文。'
  }
  const name = models.model?.display_name || '回答模型'
  if (models.model?.local) return summary ? `${name} 在本机逐份总结，记录 Token 用量。`
    : `${name} 在本机处理问题与证据，记录 Token 用量。`
  return summary ? `${name} 会在总结时处理本批资料，可能涉及全文并产生费用。`
    : `${name} 处理问题与证据，可能产生费用。`
}

export default function ModelSelect({ models, disabled, onChange, label = '回答模型' }: {
  models: Models
  disabled?: boolean
  onChange?: () => void
  label?: string
}) {
  const { model, registry, loading, choose } = models
  return <select aria-label={label} data-testid="m4-model" disabled={disabled || loading || !registry?.models.length}
    value={model?.id ?? ''} onChange={e => { choose(e.target.value); onChange?.() }}>
    {!model && <option disabled value="">{loading ? '正在读取配置' : models.blocked ? '请重新选择模型' : registry ? '默认模型未配置' : '暂时无法读取模型'}</option>}
    {registry?.models.map(m =>
      <option key={m.id} value={m.id} disabled={!m.configured}>{m.display_name}{m.local && ' · 本机'}{!m.configured && ' · 未配置'}</option>)}
  </select>
}
