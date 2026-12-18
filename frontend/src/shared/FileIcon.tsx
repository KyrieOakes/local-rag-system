import { FileCode2, FileText, FileImage, FileType2, File } from 'lucide-react'
import { formatOf } from '../library/files'

const icons = { md: FileCode2, txt: FileText, image: FileImage, docx: FileType2, pdf: File }

export default function FileIcon({ name }: { name: string }) {
  const kind = formatOf(name)
  const Icon = kind ? icons[kind] : File
  return <span className={'file-icon ' + (kind ?? '')}><Icon /></span>
}
