import { Fragment, type ReactNode } from "react";

/** Tiny, safe markdown subset: paragraphs, bullet/numbered lists, **bold**, _italic_ and [n] citations. */
export function Markdown({ text, onCite }: { text: string; onCite?: (n: number) => void }) {
  const blocks = text.trim().split(/\n{2,}/);
  return (
    <div className="space-y-2 leading-relaxed">
      {blocks.flatMap((block, i) => groupLines(block.split("\n")).map((group, g) => renderGroup(group, `${i}-${g}`, onCite)))}
    </div>
  );
}

const BULLET = /^\s*([-*•]|\d+\.)\s+/;
type Group = { kind: "list" | "para"; ordered: boolean; lines: string[] };

/** Consecutive bullet lines become one list; everything else stays a paragraph. */
function groupLines(lines: string[]): Group[] {
  const groups: Group[] = [];
  for (const line of lines) {
    const isItem = BULLET.test(line);
    const last = groups.at(-1);
    if (last && (last.kind === "list") === isItem) last.lines.push(line);
    else groups.push({ kind: isItem ? "list" : "para", ordered: /^\s*\d+\./.test(line), lines: [line] });
  }
  return groups;
}

function renderGroup(group: Group, key: string, onCite?: (n: number) => void) {
  if (group.kind === "list") {
    const List = group.ordered ? "ol" : "ul";
    return (
      <List key={key} className={`${group.ordered ? "list-decimal" : "list-disc"} space-y-1 pl-5`}>
        {group.lines.map((l, j) => (
          <li key={j}>{inline(l.replace(BULLET, ""), onCite)}</li>
        ))}
      </List>
    );
  }
  return (
    <p key={key}>
      {group.lines.map((line, j) => (
        <Fragment key={j}>
          {j > 0 && <br />}
          {inline(line, onCite)}
        </Fragment>
      ))}
    </p>
  );
}

function inline(text: string, onCite?: (n: number) => void): ReactNode[] {
  const out: ReactNode[] = [];
  const re = /(\*\*[^*]+\*\*|_[^_]+_|\[\d+\](?:,\s*\[\d+\])*)/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let k = 0;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const token = m[0];
    if (token.startsWith("**")) out.push(<strong key={k++}>{token.slice(2, -2)}</strong>);
    else if (token.startsWith("_")) out.push(<em key={k++}>{token.slice(1, -1)}</em>);
    else
      for (const n of token.match(/\d+/g) ?? []) {
        out.push(
          <button
            key={k++}
            type="button"
            onClick={() => onCite?.(Number(n))}
            className="mx-0.5 inline-flex h-4 min-w-4 items-center justify-center rounded bg-indigo-100 px-1 align-super text-[10px] font-semibold text-indigo-700 hover:bg-indigo-200 dark:bg-indigo-500/20 dark:text-indigo-200"
            aria-label={`Source ${n}`}
          >
            {n}
          </button>,
        );
      }
    last = m.index + token.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}
