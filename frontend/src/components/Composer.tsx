import {
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type ClipboardEvent,
  type KeyboardEvent,
} from 'react';
import { api, errorMessage } from '../api';
import type { ChatMessage, ImageUsageMode, NotifyFn, Session } from '../types';
import { formatSize } from '../lib/format';
import { Icon } from './Icon';
import { ImagePreview } from './ImagePreview';
import { Spinner } from './common';

interface ComposerProps {
  session: Session | null;
  captureSessionId: string | undefined;
  disabledReason: string | null;
  maxUploadMb: number;
  supportsImages: boolean;
  notify: NotifyFn;
  onSent: (message: ChatMessage, returnedSession: Session | null) => void;
}

interface SelectedFile {
  file: File;
  usageMode: ImageUsageMode;
}

function isImageFile(file: File): boolean {
  return (
    file.type.startsWith('image/') ||
    /\.(png|jpg|jpeg|gif|webp|bmp|tif|tiff|heic|svg)$/i.test(file.name)
  );
}

const IMAGE_EXT_BY_MIME: Record<string, string> = {
  'image/png': 'png',
  'image/jpeg': 'jpg',
  'image/jpg': 'jpg',
  'image/gif': 'gif',
  'image/webp': 'webp',
  'image/bmp': 'bmp',
  'image/svg+xml': 'svg',
  'image/tiff': 'tiff',
  'image/heic': 'heic',
};

function pasteStamp(): string {
  const now = new Date();
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
}

export function Composer({
  session,
  captureSessionId,
  disabledReason,
  maxUploadMb,
  supportsImages,
  notify,
  onSent,
}: ComposerProps) {
  const [text, setText] = useState('');
  const [files, setFiles] = useState<SelectedFile[]>([]);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const locked = disabledReason !== null;
  const placeholder = locked
    ? '暂不可输入…'
    : session
      ? '记录中：写下想法、进展或待办…'
      : '随手记点什么…';
  const limitBytes = maxUploadMb > 0 ? maxUploadMb * 1024 * 1024 : 0;

  // 图片能力关闭时，移除已选择但尚未发送的图片文件。
  useEffect(() => {
    if (supportsImages) return;
    setFiles((previous) => {
      const next = previous.filter((item) => !isImageFile(item.file));
      return next.length === previous.length ? previous : next;
    });
  }, [supportsImages]);

  const addFiles = (event: ChangeEvent<HTMLInputElement>) => {
    const picked = event.target.files ? Array.from(event.target.files) : [];
    event.target.value = '';
    if (picked.length === 0) return;

    const rejectedSize: string[] = [];
    const rejectedImages: string[] = [];
    const accepted: File[] = [];
    for (const file of picked) {
      if (limitBytes > 0 && file.size > limitBytes) {
        rejectedSize.push(file.name);
        continue;
      }
      if (!supportsImages && isImageFile(file)) {
        rejectedImages.push(file.name);
        continue;
      }
      accepted.push(file);
    }

    const messages: string[] = [];
    if (rejectedImages.length > 0) {
      messages.push(
        `当前大模型能力为「仅文本」，不支持图片上传：${rejectedImages
          .map((name) => `「${name}」`)
          .join('')}。可在右上角设置中把模型能力改为「文本 + 图片」。`,
      );
    }
    if (rejectedSize.length > 0) {
      messages.push(`「${rejectedSize.join('」「')}」超过 ${maxUploadMb}MB 上限，未添加。`);
    }
    if (messages.length > 0) {
      const message = messages.join(' ');
      setError(message);
      notify(message, 'error');
    }

    if (accepted.length > 0) {
      setFiles((previous) => {
        const next = [...previous];
        for (const file of accepted) {
          const duplicated = next.some(
            (item) =>
              item.file.name === file.name &&
              item.file.size === file.size &&
              item.file.lastModified === file.lastModified,
          );
          if (!duplicated) next.push({ file, usageMode: 'auto' });
        }
        return next;
      });
      setError(null);
    }
  };

  const handlePaste = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    if (locked || sending) return;
    const clipboard = event.clipboardData;
    if (!clipboard) return;

    const rawImages: File[] = [];
    for (const item of Array.from(clipboard.items ?? [])) {
      if (item.kind !== 'file') continue;
      const file = item.getAsFile();
      if (file && isImageFile(file)) rawImages.push(file);
    }
    if (rawImages.length === 0) {
      for (const file of Array.from(clipboard.files ?? [])) {
        if (isImageFile(file)) rawImages.push(file);
      }
    }
    if (rawImages.length === 0) return;

    // 有图片时阻止浏览器把文件路径/HTML 文本插入输入框，仅接收图片。
    event.preventDefault();
    if (!supportsImages) {
      const message =
        '当前大模型能力为「仅文本」，不支持粘贴图片；可在右上角设置中把模型能力改为「文本 + 图片」。';
      setError(message);
      notify(message, 'error');
      return;
    }

    const rejected: string[] = [];
    const accepted: File[] = [];
    const stamp = pasteStamp();
    rawImages.forEach((raw, index) => {
      const label = raw.name || `粘贴图片-${index + 1}`;
      if (limitBytes > 0 && raw.size > limitBytes) {
        rejected.push(label);
        return;
      }
      const mime = raw.type || 'image/png';
      const ext = IMAGE_EXT_BY_MIME[mime.toLowerCase()] || 'png';
      const name = `粘贴图片-${stamp}-${index + 1}.${ext}`;
      accepted.push(
        new File([raw], name, {
          type: mime,
          lastModified: Date.now(),
        }),
      );
    });

    const messages: string[] = [];
    if (rejected.length > 0) {
      messages.push(`粘贴的图片「${rejected.join('」「')}」超过 ${maxUploadMb}MB 上限，未添加。`);
    }
    if (messages.length > 0) {
      const message = messages.join(' ');
      setError(message);
      notify(message, 'error');
    }

    if (accepted.length > 0) {
      setFiles((previous) => {
        const next = [...previous];
        for (const file of accepted) {
          const duplicated = next.some(
            (item) => item.file.name === file.name && item.file.size === file.size,
          );
          if (!duplicated) next.push({ file, usageMode: 'auto' });
        }
        return next;
      });
      if (messages.length === 0) setError(null);
    }
  };

  const removeFile = (index: number) => {
    setFiles((previous) => previous.filter((_, position) => position !== index));
  };

  const setFileUsage = (index: number, usageMode: ImageUsageMode) => {
    setFiles((previous) =>
      previous.map((item, position) => (position === index ? { ...item, usageMode } : item)),
    );
  };

  const handleSend = async () => {
    if (sending || locked) return;
    const trimmed = text.trim();
    if (trimmed.length === 0 && files.length === 0) {
      const message = '请输入内容或选择文件后再发送。';
      setError(message);
      notify(message, 'error');
      return;
    }

    setSending(true);
    setError(null);
    try {
      const attachmentRefs: { id: string; usage_mode: ImageUsageMode }[] = [];
      for (const item of files) {
        const response = await api.uploadFile(item.file, item.usageMode);
        if (!response?.attachment?.id) {
          throw new Error(`文件「${item.file.name}」上传失败，请重试`);
        }
        // 用途按“本次消息”传给后端：同一张图在不同消息/纪要里可以分别作为来源或插图。
        attachmentRefs.push({ id: response.attachment.id, usage_mode: item.usageMode });
      }
      const payload: {
        text?: string;
        attachments?: { id: string; usage_mode: ImageUsageMode }[];
        capture_session_id?: string;
      } = {};
      if (trimmed.length > 0) payload.text = trimmed;
      if (attachmentRefs.length > 0) payload.attachments = attachmentRefs;
      if (captureSessionId) payload.capture_session_id = captureSessionId;

      const response = await api.postMessage(payload);
      if (!response?.message) throw new Error('后端未返回消息，请稍后重试');
      onSent(response.message, response.session ?? null);
      setText('');
      setFiles([]);
    } catch (sendError) {
      const message = errorMessage(sendError);
      setError(message);
      notify(message, 'error');
    } finally {
      setSending(false);
    }
  };

  const insertNewline = (textarea: HTMLTextAreaElement) => {
    const start = textarea.selectionStart ?? textarea.value.length;
    const end = textarea.selectionEnd ?? start;
    const next = `${textarea.value.slice(0, start)}\n${textarea.value.slice(end)}`;
    setText(next);
    if (error) setError(null);
    window.requestAnimationFrame(() => {
      textarea.selectionStart = start + 1;
      textarea.selectionEnd = start + 1;
    });
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== 'Enter') return;
    // 中文输入法选词时的 Enter 不触发发送。
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    // Ctrl / ⌘ + Enter 换行；Shift + Enter 也保留换行习惯。
    if (event.ctrlKey || event.metaKey) {
      event.preventDefault();
      insertNewline(event.currentTarget);
      return;
    }
    if (event.shiftKey) return;
    // Enter 直接发送。
    event.preventDefault();
    if (sending || locked) return;
    if (text.trim().length === 0 && files.length === 0) return;
    void handleSend();
  };

  return (
    <div className="composer">
      {locked && (
        <div className="composer-locked">
          <Icon name="clock" size={14} />
          <span>{disabledReason}</span>
        </div>
      )}

      {files.length > 0 && (
        <div className="composer-files">
          {files.map((item, index) => (
            <div
              className={`file-chip${isImageFile(item.file) ? ' is-image' : ''}`}
              key={`${item.file.name}-${item.file.size}-${index}`}
            >
              {isImageFile(item.file) ? (
                <ImagePreview file={item.file} alt={item.file.name} size="sm" />
              ) : (
                <Icon name="file" size={14} />
              )}
              <span className="file-chip-name" title={item.file.name}>
                {item.file.name}
              </span>
              <span className="file-chip-size">{formatSize(item.file.size)}</span>
              {isImageFile(item.file) && (
                <select
                  className="file-chip-role"
                  value={item.usageMode}
                  disabled={sending}
                  aria-label={`设置 ${item.file.name} 的用途`}
                  onChange={(event) => setFileUsage(index, event.target.value as ImageUsageMode)}
                >
                  <option value="auto">自动判断</option>
                  <option value="source">内容来源</option>
                  <option value="illustration">纪要插图</option>
                </select>
              )}
              <button
                type="button"
                className="file-remove"
                onClick={() => removeFile(index)}
                aria-label={`移除 ${item.file.name}`}
                disabled={sending}
              >
                <Icon name="close" size={12} />
              </button>
            </div>
          ))}
        </div>
      )}

      {error && (
        <div className="composer-error" role="alert">
          <Icon name="alert" size={13} />
          <span>{error}</span>
        </div>
      )}

      <div className="composer-input-row">
        <textarea
          className="textarea composer-textarea"
          rows={3}
          value={text}
          placeholder={placeholder}
          disabled={locked || sending}
          onChange={(event) => {
            setText(event.target.value);
            if (error) setError(null);
          }}
          onKeyDown={handleKeyDown}
          onPaste={handlePaste}
        />
      </div>

      <div className="composer-toolbar">
        <input
          ref={fileInputRef}
          type="file"
          multiple
          className="visually-hidden"
          accept={
            supportsImages
              ? 'image/*,.pdf,.doc,.docx,.txt,.md,.json,.csv,.log,.yaml,.yml'
              : '.pdf,.doc,.docx,.txt,.md,.json,.csv,.log,.yaml,.yml'
          }
          onChange={addFiles}
          tabIndex={-1}
        />
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          onClick={() => fileInputRef.current?.click()}
          disabled={locked || sending}
        >
          <Icon name="attach" size={14} />
          选择文件
        </button>
        <span className="composer-hint">
          {maxUploadMb > 0 ? `单个文件 ≤ ${maxUploadMb}MB · ` : ''}
          {supportsImages ? '支持粘贴图片 · ' : '当前仅支持文本/文档 · '}
          Enter 发送 · Ctrl / ⌘ + Enter 换行
        </span>
        <button
          type="button"
          className="btn btn-primary btn-sm composer-send"
          onClick={() => void handleSend()}
          disabled={locked || sending}
        >
          {sending ? (
            <>
              <Spinner size={13} />
              发送中…
            </>
          ) : (
            <>
              <Icon name="send" size={14} />
              发送
            </>
          )}
        </button>
      </div>
    </div>
  );
}
