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
  /** 服务端是否启用链接剪藏（capabilities.url_import，缺省视为启用）。 */
  urlImportEnabled?: boolean;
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
  urlImportEnabled = true,
  notify,
  onSent,
}: ComposerProps) {
  const [text, setText] = useState('');
  const [files, setFiles] = useState<SelectedFile[]>([]);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // 链接剪藏（v0.5）：工具栏入口 + 内联面板，不改变原有发送流程。
  const [linkOpen, setLinkOpen] = useState(false);
  const [linkUrl, setLinkUrl] = useState('');
  const [linkTitle, setLinkTitle] = useState('');
  const [linkImporting, setLinkImporting] = useState(false);
  const [linkError, setLinkError] = useState<string | null>(null);
  const linkInputRef = useRef<HTMLInputElement | null>(null);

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

  // 输入框禁用（归档/丢弃）或切换会话时，收起链接收藏面板。
  useEffect(() => {
    setLinkOpen(false);
    setLinkError(null);
  }, [captureSessionId, disabledReason]);

  const openLinkPanel = () => {
    if (locked || sending || linkImporting || !urlImportEnabled) return;
    if (linkOpen) {
      setLinkOpen(false);
      setLinkError(null);
      return;
    }
    setLinkError(null);
    setLinkOpen(true);
    window.setTimeout(() => linkInputRef.current?.focus(), 30);
  };

  const closeLinkPanel = () => {
    if (linkImporting) return;
    setLinkOpen(false);
    setLinkError(null);
  };

  const handleImportLink = async () => {
    if (sending || linkImporting || locked) return;
    const url = linkUrl.trim();
    if (!url) {
      setLinkError('请输入要收藏的链接地址。');
      return;
    }
    if (!/^https?:\/\//i.test(url)) {
      setLinkError('请输入以 http:// 或 https:// 开头的链接地址。');
      return;
    }
    setLinkImporting(true);
    setLinkError(null);
    try {
      const response = await api.importUrl({
        url,
        session_id: captureSessionId ?? null,
        title: linkTitle.trim() || null,
      });
      if (!response?.message) throw new Error('后端未返回收藏的消息，请稍后重试');
      onSent(response.message, response.session ?? null);
      const source = response.source;
      const label = (source?.title || source?.final_url || url).trim();
      const truncatedNote = source?.truncated ? '（正文较长，已按上限截断）' : '';
      notify(`已收藏链接「${label}」${truncatedNote}`, 'success');
      setLinkOpen(false);
      setLinkUrl('');
      setLinkTitle('');
    } catch (linkFailure) {
      const message = errorMessage(linkFailure);
      setLinkError(message);
      notify(message, 'error');
    } finally {
      setLinkImporting(false);
    }
  };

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
    if (sending || locked || linkImporting) return;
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
    if (sending || locked || linkImporting) return;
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

      {linkOpen && (
        <form
          className="composer-link-panel"
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            void handleImportLink();
          }}
        >
          <div className="composer-link-head">
            <span className="composer-link-heading">
              <Icon name="link" size={13} />
              收藏链接
            </span>
            <span className="composer-link-target">
              {captureSessionId ? '将加入当前纪要' : '将保存为随手记录'}
            </span>
            <button
              type="button"
              className="icon-btn composer-link-close"
              aria-label="关闭链接收藏"
              onClick={closeLinkPanel}
              disabled={linkImporting}
            >
              <Icon name="close" size={14} />
            </button>
          </div>
          <div className="composer-link-fields">
            <input
              ref={linkInputRef}
              id="composer-link-url"
              className="input composer-link-url"
              type="url"
              inputMode="url"
              autoComplete="off"
              spellCheck={false}
              placeholder="https://example.com/article"
              value={linkUrl}
              disabled={locked || sending || linkImporting}
              onChange={(event) => {
                setLinkUrl(event.target.value);
                if (linkError) setLinkError(null);
              }}
              onKeyDown={(event) => {
                if (event.key === 'Escape') closeLinkPanel();
              }}
            />
            <input
              id="composer-link-title"
              className="input composer-link-title"
              type="text"
              maxLength={200}
              placeholder="标题（可选）"
              value={linkTitle}
              disabled={locked || sending || linkImporting}
              onChange={(event) => setLinkTitle(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Escape') closeLinkPanel();
              }}
            />
          </div>
          {linkError && (
            <div className="composer-link-error" role="alert">
              <Icon name="alert" size={13} />
              <span>{linkError}</span>
            </div>
          )}
          <div className="composer-link-actions">
            <span className="composer-link-hint">
              抓取网页正文并保存为一条记录；失败不影响已有内容。
            </span>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={closeLinkPanel}
              disabled={linkImporting}
            >
              取消
            </button>
            <button
              type="submit"
              className="btn btn-soft btn-sm"
              disabled={locked || sending || linkImporting || linkUrl.trim().length === 0}
            >
              {linkImporting ? (
                <>
                  <Spinner size={12} />
                  收藏中…
                </>
              ) : (
                <>
                  <Icon name="link" size={13} />
                  收藏链接
                </>
              )}
            </button>
          </div>
        </form>
      )}

      <div className="composer-input-row">
        <textarea
          className="textarea composer-textarea"
          rows={3}
          value={text}
          placeholder={placeholder}
          disabled={locked || sending || linkImporting}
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
          disabled={locked || sending || linkImporting}
        >
          <Icon name="attach" size={14} />
          选择文件
        </button>
        <button
          type="button"
          className={`btn btn-ghost btn-sm${linkOpen ? ' is-active' : ''}`}
          onClick={openLinkPanel}
          disabled={locked || sending || linkImporting || !urlImportEnabled}
          aria-expanded={linkOpen}
          title={
            !urlImportEnabled
              ? '当前服务未启用链接剪藏'
              : '收藏网页链接：抓取正文并保存为一条记录'
          }
        >
          <Icon name="link" size={14} />
          链接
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
          disabled={locked || sending || linkImporting}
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
