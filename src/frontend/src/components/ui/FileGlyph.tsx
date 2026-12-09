import { File, FileArchive, FileImage, FileText, Presentation, Table2 } from 'lucide-react';

const GLYPHS: Array<[RegExp, typeof File]> = [
  [/\.(xlsx?|csv|tsv)$/i, Table2],
  [/\.(pptx?|key)$/i, Presentation],
  [/\.(docx?|wps|txt|md|rtf|json|html?)$/i, FileText],
  [/\.(png|jpe?g|gif|webp|bmp|svg|avif|ico)$/i, FileImage],
  [/\.(zip|rar|7z|tar|gz|tgz)$/i, FileArchive],
];

/** 文件列表里的单色类型图标。 */
export function FileGlyph({ name }: { name: string }) {
  const Glyph = GLYPHS.find(([pattern]) => pattern.test(name))?.[1] ?? File;
  return <Glyph aria-hidden="true" />;
}
