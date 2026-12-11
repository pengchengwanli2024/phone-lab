const HOST_NAME = 'com.phonelab.commerce.companion';
const out = document.getElementById('output');
const btn = document.getElementById('captureBtn');
const caseInput = document.getElementById('caseId');

btn.addEventListener('click', async () => {
  btn.disabled = true;
  out.textContent = '正在提取当前页面商品结构...';
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab || !tab.id) throw new Error('未找到活动标签页');
    const [{ result }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      files: ['content.js'],
    });
    if (!result || !result.url) throw new Error('未能读取当前页面');
    const payload = { ...result, case_id: (caseInput.value || '').trim() || null };
    out.textContent = '正在通过 Native Messaging 发送到本机 Phone-Lab...';
    chrome.runtime.sendNativeMessage(HOST_NAME, payload, (reply) => {
      if (chrome.runtime.lastError) {
        out.textContent = 'Native Host 未注册或连接失败：' + chrome.runtime.lastError.message;
      } else {
        out.textContent = JSON.stringify(reply, null, 2);
      }
      btn.disabled = false;
    });
  } catch (err) {
    out.textContent = '采集失败：' + (err && err.message ? err.message : String(err));
    btn.disabled = false;
  }
});
