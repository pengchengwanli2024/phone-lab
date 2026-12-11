(() => {
  const host = location.hostname.toLowerCase();
  let site = 'generic';
  if (host.includes('1688.com')) site = '1688';
  else if (host.includes('ozon.ru')) site = 'ozon';
  else if (host.includes('amazon.')) site = 'amazon';
  else if (host.includes('mercadolibre.') || host.includes('mercadolivre.')) site = 'mercado';
  else if (host.includes('mengla') || host.includes('mpstats')) site = 'analytics';

  const pickText = (selectors) => {
    for (const sel of selectors) {
      const el = document.querySelector(sel);
      if (el && el.textContent && el.textContent.trim()) return el.textContent.trim().slice(0, 300);
    }
    return '';
  };

  const title = pickText(['h1', '[data-widget="webProductHeading"] h1', '#productTitle', '.title-text']) || document.title.slice(0, 300);
  const priceText = pickText([
    '[data-widget="webPrice"] span',
    '.price-text',
    '.a-price .a-offscreen',
    '.andes-money-amount__fraction',
    '[class*="price"]',
  ]);
  const images = Array.from(document.querySelectorAll('img'))
    .map((img) => img.currentSrc || img.src || '')
    .filter((src) => /^https:\/\//i.test(src) && !/avatar|icon|logo|sprite/i.test(src))
    .filter((src, idx, arr) => arr.indexOf(src) === idx)
    .slice(0, 12);

  return {
    schema: 'phone-lab-companion-capture-v1',
    site,
    url: location.href,
    title,
    price_text: priceText,
    images,
    observed_at: new Date().toISOString(),
  };
})();
