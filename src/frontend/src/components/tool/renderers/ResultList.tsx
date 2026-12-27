import type { ReactNode } from 'react';

export interface ResultListItem {
  title: string;
  text?: string;
  /** Short grey note at the end of the title line (relevance, site). */
  note?: string;
  onOpen?: () => void;
  /** Opens a page instead of the detail dialog. */
  href?: string;
  extra?: ReactNode;
}

/** Entries of a retrieval result: title and one line of text, the whole row opens the entry. */
export function ResultList({ items }: { items: ResultListItem[] }) {
  return (
    <div className="jx-tr-box">
      {items.map((item, index) => {
        const content = <>
          <span className="jx-tr-itemHead"><span className="jx-tr-itemTitle">{item.title}</span>{item.note && <span className="jx-tr-itemNote">{item.note}</span>}</span>
          {item.text && <span className="jx-tr-itemText">{item.text}</span>}
        </>;
        return (
          <div key={index} className="jx-tr-item">
            {item.href ? <a className="jx-tr-itemOpen" href={item.href} target="_blank" rel="noopener noreferrer">{content}</a>
              : item.onOpen ? <button type="button" className="jx-tr-itemOpen" onClick={item.onOpen}>{content}</button>
              : <div className="jx-tr-itemOpen">{content}</div>}
            {item.extra && <div className="jx-tr-itemExtra">{item.extra}</div>}
          </div>
        );
      })}
    </div>
  );
}
