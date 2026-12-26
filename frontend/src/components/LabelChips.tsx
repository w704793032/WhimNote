import { labelMeta, normalizeLabels } from '../lib/labels';

interface LabelChipsProps {
  labels?: readonly string[] | null;
  className?: string;
}

/** 以中文名 + 颜色展示消息标签（决议/待办/证据/重点/存疑）。 */
export function LabelChips({ labels, className }: LabelChipsProps) {
  const list = normalizeLabels(labels);
  if (list.length === 0) return null;
  return (
    <span className={className ? `label-chips ${className}` : 'label-chips'}>
      {list.map((value) => {
        const meta = labelMeta(value);
        return (
          <span
            className={`label-chip label-chip-${meta.tone}`}
            key={value}
            title={meta.description || undefined}
          >
            {meta.label}
          </span>
        );
      })}
    </span>
  );
}
