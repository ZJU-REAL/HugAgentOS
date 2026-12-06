import type { KeyboardEvent, ReactNode } from 'react';
import { Button, Input, type ButtonProps } from 'antd';
import { ChevronDown } from 'lucide-react';

interface DraftCardProps {
  /** 上面一行的选择：归谁、放哪、什么时候 */
  chips: ReactNode;
  title: string;
  titlePlaceholder: string;
  onTitleChange: (value: string) => void;
  titleMaxLength: number;
  body: string;
  bodyPlaceholder: string;
  onBodyChange: (value: string) => void;
  bodyMaxLength: number;
  /** 需要在原地展开的设置 */
  children?: ReactNode;
  actions: ReactNode;
  /** 没能提交的原因，写在卡片下面 */
  error?: ReactNode;
  onSubmit: () => void;
}

/** 在页面里直接新建：和对话输入框同一种样子，上面一行选项，下面写内容。 */
export function DraftCard({ chips, title, titlePlaceholder, onTitleChange, titleMaxLength, body, bodyPlaceholder,
  onBodyChange, bodyMaxLength, children, actions, error, onSubmit }: DraftCardProps) {
  const submitKey = (event: KeyboardEvent) => {
    if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) { event.preventDefault(); onSubmit(); }
  };
  return <div className="jx-draft" onKeyDown={submitKey}>
    <div className="jx-draftCard">
      <div className="jx-draftChips">{chips}</div>
      <div className="jx-draftBody">
        <Input className="jx-draftTitle" variant="borderless" value={title} maxLength={titleMaxLength}
          placeholder={titlePlaceholder} aria-label={titlePlaceholder} onChange={event => onTitleChange(event.target.value)} />
        <Input.TextArea variant="borderless" autoFocus value={body} maxLength={bodyMaxLength} autoSize={{ minRows: 2, maxRows: 10 }}
          placeholder={bodyPlaceholder} aria-label={bodyPlaceholder} onChange={event => onBodyChange(event.target.value)} />
        {children}
        <div className="jx-draftActions">{actions}</div>
      </div>
    </div>
    {error && <div className="jx-draftError" role="alert">{error}</div>}
  </div>;
}

/** 选项行里的一个选择，点开是菜单或浮层。 */
export function DraftChip({ icon, children, ...rest }: Omit<ButtonProps, 'type' | 'size'>) {
  return <Button type="text" size="small" className="jx-draftChip" icon={icon} {...rest}>{children}<ChevronDown /></Button>;
}
