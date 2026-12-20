/** Optional Telegram ephemeral previews; final messages remain OpenClaw-owned.
 * Bot API: https://core.telegram.org/bots/api#sendmessagedraft
 * https://core.telegram.org/bots/api#sendrichmessagedraft
 */
import { randomInt } from 'node:crypto';

export function nativeDraftEnabled({ switchEnabled, chatType, laneName, streamMode }) {
  return switchEnabled === '1' && chatType === 'direct' && laneName === 'answer' && streamMode === 'partial';
}

export function createNativeDraftPreview({ enabled, api, chatId, threadParams, warn, newId = () => randomInt(1, 2147483647) }) {
  let disabled = !enabled || !Number.isSafeInteger(Number(chatId)) || Number(chatId) <= 0;
  let activeGeneration;
  let draftId;
  let previewGeneration;
  return {
    hasPreview: (generation) => previewGeneration === generation,
    async send(page, generation) {
      if (disabled) return false;
      if (activeGeneration !== generation) {
        activeGeneration = generation;
        draftId = newId();
      }
      const common = { chat_id: Number(chatId), draft_id: draftId,
        ...(threadParams?.message_thread_id !== undefined ? { message_thread_id: threadParams.message_thread_id } : {}) };
      try {
        let result;
        if (page.richMessage && typeof api.raw?.sendRichMessageDraft === 'function') {
          result = await api.raw.sendRichMessageDraft({ ...common, rich_message: page.richMessage });
        } else {
          if (typeof api.raw?.sendMessageDraft !== 'function') throw new Error('draft API unavailable');
          // A rich page cannot safely be passed as Telegram legacy HTML. Use its plain projection.
          const html = !page.richMessage && page.sourceTextMode === 'html';
          const text = html ? page.htmlText ?? page.sourceText : page.plainText;
          if (page.plainText.length > 4096) throw new Error('plain draft exceeds Telegram limit');
          result = await api.raw.sendMessageDraft({ ...common, text, ...(html ? { parse_mode: 'HTML' } : {}) });
        }
        if (result !== true) throw new Error('draft API did not confirm preview');
        previewGeneration = generation;
        return true;
      } catch {
        // Ephemeral acknowledgement is never a durable receipt. Disable for this stream;
        // the existing persistent preview/final path handles its own retries and receipts.
        disabled = true;
        try { warn?.('telegram native draft unavailable; using persistent preview transport'); } catch {}
        return false;
      }
    }
  };
}
