(() => {
  const host = (location.hostname || '').toLowerCase();
  const href = location.href || '';
  const pathname = location.pathname || '';

  const cleanText = (value, maxLen = 200) =>
    String(value || '')
      .replace(/[\u0000-\u001f\u007f]+/g, ' ')
      .replace(/\s+/g, ' ')
      .trim()
      .slice(0, maxLen);

  const pickText = (selectors, maxLen = 200) => {
    for (const sel of selectors) {
      const el = document.querySelector(sel);
      if (el && el.textContent) {
        const text = cleanText(el.textContent, maxLen);
        if (text) return text;
      }
    }
    return '';
  };

  const pickAttr = (selectors, attr, maxLen = 120) => {
    for (const sel of selectors) {
      const el = document.querySelector(sel);
      if (el) {
        const val = el.getAttribute(attr);
        if (val) {
          const text = cleanText(val, maxLen);
          if (text) return text;
        }
      }
    }
    return '';
  };

  const AMAZON_MARKETS = [
    ['amazon.com.mx', { market: 'MX', currency: 'MXN' }],
    ['amazon.co.uk', { market: 'UK', currency: 'GBP' }],
    ['amazon.com', { market: 'US', currency: 'USD' }],
    ['amazon.ca', { market: 'CA', currency: 'CAD' }],
    ['amazon.de', { market: 'DE', currency: 'EUR' }],
    ['amazon.fr', { market: 'FR', currency: 'EUR' }],
    ['amazon.it', { market: 'IT', currency: 'EUR' }],
    ['amazon.es', { market: 'ES', currency: 'EUR' }],
    ['amazon.ae', { market: 'AE', currency: 'AED' }],
    ['amazon.sa', { market: 'SA', currency: 'SAR' }],
  ];

  const MERCADO_MARKETS = [
    ['mercadolibre.com.mx', { market: 'MX', currency: 'MXN' }],
    ['mercadolivre.com.br', { market: 'BR', currency: 'BRL' }],
    ['mercadolibre.cl', { market: 'CL', currency: 'CLP' }],
    ['mercadolibre.com.co', { market: 'CO', currency: 'COP' }],
    ['mercadolibre.com.ar', { market: 'AR', currency: 'ARS' }],
  ];

  const matchHostSuffix = (table) => {
    for (const [suffix, info] of table) {
      if (host === suffix || host.endsWith('.' + suffix)) return info;
    }
    return null;
  };

  const detectAnalyticsHost = () => {
    if (host === 'mengla.net' || host.endsWith('.mengla.net') || host === 'mola.cn' || host.endsWith('.mola.cn')) return 'MoLA';
    if (host === 'mpstats.io' || host.endsWith('.mpstats.io')) return 'MPSTATS';
    if (host === 'sellersprite.com' || host.endsWith('.sellersprite.com')) return 'SellerSprite';
    if (host === 'helium10.com' || host.endsWith('.helium10.com')) return 'Helium10';
    return '';
  };

  const detectAnalyticsOverlay = () => {
    const overlays = [
      ['SellerSprite', '[id*="sellersprite"], [class*="sellersprite"], [class*="seller-sprite"]'],
      ['Helium10', '[id*="helium10"], [class*="helium10"], [id*="h10-"]'],
      ['MPSTATS', '[id*="mpstats"], [class*="mpstats"]'],
      ['MoLA', '[id*="mengla"], [class*="mengla"], [class*="mola-plugin"]'],
    ];
    for (const [name, sel] of overlays) {
      const node = document.querySelector(sel);
      if (node) {
        return {
          source: name,
          summary: cleanText(node.textContent || '', 200),
        };
      }
    }
    return null;
  };

  const amazonInfo = matchHostSuffix(AMAZON_MARKETS);
  const mercadoInfo = matchHostSuffix(MERCADO_MARKETS);
  const analyticsHost = detectAnalyticsHost();

  let site = 'generic';
  if (host === '1688.com' || host.endsWith('.1688.com')) site = '1688';
  else if (host === 'ozon.ru' || host.endsWith('.ozon.ru') || host === 'ozon.com' || host.endsWith('.ozon.com')) site = 'ozon';
  else if (amazonInfo) site = 'amazon';
  else if (mercadoInfo) site = 'mercado';
  else if (analyticsHost) site = 'analytics';

  const metadata = {};
  const setMeta = (key, val) => {
    const cleaned = cleanText(val, 200);
    if (cleaned) metadata[key] = cleaned;
  };

  let title = '';
  let priceText = '';

  if (site === '1688') {
    const offerMatch = pathname.match(/\/offer\/(\d+)\.html/i) || href.match(/[?&]offerId=(\d+)/i);
    setMeta('item_id', offerMatch ? offerMatch[1] : pickAttr(['[data-offer-id]'], 'data-offer-id'));
    setMeta('market', 'CN');
    setMeta('currency', 'CNY');
    title = pickText(['.title-text', 'h1.d-title', '.offer-title-text', 'h1'], 300);
    priceText = pickText(
      ['.price-box', '.price-text', '.step-price-wrapper', '.price-content', '[class*="price-num"]', '[class*="price"]'],
      120
    );
    setMeta('moq_text', pickText(['.start-quantity', '.step-unit-box', '.begin-amount', '[class*="moq"]', '[class*="begin-num"]']));
    setMeta('merchant', pickText(['.shop-company-name', '.company-name', '.shop-name-text', '[class*="shop-name"]', '[class*="companyName"]']));
    setMeta('rating_text', pickText(['.shop-score', '[class*="score"]', '[class*="repurchase"]']));
  } else if (site === 'ozon') {
    const skuMatch =
      pathname.match(/\/product\/(?:[^/]*?-)?(\d+)(?:\/|$)/i) ||
      pathname.match(/\/context\/detail\/id\/(\d+)/i);
    const widgetSku = pickText(['[data-widget="webDetailSKU"]'], 60);
    const widgetDigits = widgetSku.match(/(\d{5,})/);
    setMeta('item_id', skuMatch ? skuMatch[1] : widgetDigits ? widgetDigits[1] : '');
    setMeta('market', 'RU');
    setMeta('currency', 'RUB');
    title = pickText(['[data-widget="webProductHeading"] h1', 'h1'], 300);
    priceText = pickText(
      ['[data-widget="webPrice"]', '[data-widget="webPrice"] span', '[class*="price"]'],
      120
    );
    setMeta('rating_text', pickText(['[data-widget="webSingleProductScore"]', '[data-widget="webReviewProductScore"]', '[class*="rating"]']));
    setMeta('merchant', pickText(['[data-widget="webCurrentSeller"] a', '[data-widget="webCurrentSeller"]', '[data-widget="webSeller"] a']));
    setMeta('fulfillment_hint', pickText(['[data-widget="webDelivery"]', '[data-widget="webDeliveryInfo"]']));
  } else if (site === 'amazon') {
    const asinMatch =
      pathname.match(/\/(?:dp|gp\/product|gp\/aw\/d)\/([A-Z0-9]{10})(?:[/?]|$)/i) ||
      href.match(/[?&]asin=([A-Z0-9]{10})/i);
    const asin = asinMatch
      ? asinMatch[1].toUpperCase()
      : (pickAttr(['input#ASIN', '[data-asin]'], 'value') || pickAttr(['[data-asin]'], 'data-asin')).toUpperCase();
    setMeta('item_id', /^[A-Z0-9]{10}$/.test(asin) ? asin : '');
    if (amazonInfo) {
      setMeta('market', amazonInfo.market);
      setMeta('currency', amazonInfo.currency);
    }
    title = pickText(['#productTitle', '#title', 'h1'], 300);
    priceText = pickText(
      [
        '#corePrice_feature_div .a-price .a-offscreen',
        '#corePriceDisplay_desktop_feature_div .a-price .a-offscreen',
        '#priceblock_ourprice',
        '#priceblock_dealprice',
        '.a-price .a-offscreen',
      ],
      120
    );
    setMeta(
      'merchant',
      pickText([
        '#sellerProfileTriggerId',
        '[tabular-attribute-name="Sold by"] .tabular-buybox-text',
        '#merchant-info',
      ])
    );
    setMeta(
      'fulfillment_hint',
      pickText([
        '[tabular-attribute-name="Ships from"] .tabular-buybox-text',
        '#fulfillerInfoFeature_feature_div .offer-display-feature-text-message',
      ])
    );
    const findBsrText = () => {
      const direct = pickText(['#SalesRank'], 80);
      if (direct) return direct;
      const nodes = document.querySelectorAll('#detailBulletsWrapper_feature_div li, #productDetails_detailBullets_sections1 tr');
      for (const node of nodes) {
        const txt = cleanText(node.textContent || '', 120);
        if (/best\s*sellers?\s*rank|bestseller|clasificaci[oó]n|classement|classifica|排名/i.test(txt)) {
          return txt.slice(0, 80);
        }
      }
      return '';
    };
    const ratingBits = [
      pickText(['#acrPopover', '[data-hook="rating-out-of-text"]', '.a-icon-alt'], 60),
      pickText(['#acrCustomerReviewText', '[data-hook="total-review-count"]'], 60),
      findBsrText(),
    ].filter(Boolean);
    setMeta('rating_text', ratingBits.join(' | '));
  } else if (site === 'mercado') {
    const mlMatch = href.match(/\b((?:ML[MBCA]|MCO)-?\d{6,})\b/i);
    const rawItemId = mlMatch ? mlMatch[1].toUpperCase().replace('-', '') : pickAttr(['input[name="item_id"]'], 'value');
    setMeta('item_id', rawItemId);
    if (mercadoInfo) {
      setMeta('market', mercadoInfo.market);
      setMeta('currency', mercadoInfo.currency);
    }
    title = pickText(['.ui-pdp-title', 'h1'], 300);
    const sym = pickText(['.ui-pdp-price__second-line .andes-money-amount__currency-symbol', '.andes-money-amount__currency-symbol'], 12);
    const frac = pickText(['.ui-pdp-price__second-line .andes-money-amount__fraction', '.andes-money-amount__fraction'], 40);
    const cents = pickText(['.ui-pdp-price__second-line .andes-money-amount__cents', '.andes-money-amount__cents'], 12);
    priceText = frac ? cleanText(`${sym}${frac}${cents ? '.' + cents : ''}`, 120) : pickText(['[class*="price"]'], 120);
    setMeta('merchant', pickText(['.ui-pdp-seller__link-trigger', '.ui-pdp-seller__header__title', '.ui-seller-info__status-info__title']));
    setMeta('sold_text', pickText(['.ui-pdp-subtitle', '.ui-pdp-header__subtitle']));
    const repBits = [
      pickText(['.ui-pdp-review__rating'], 30),
      pickText(['.ui-pdp-review__amount'], 40),
      pickText(['.ui-seller-data-status__title', '.ui-pdp-seller__status-title'], 100),
    ].filter(Boolean);
    setMeta('rating_text', repBits.join(' | '));
    const hasFull = document.querySelector('.ui-pdp-icon--full, [class*="full-icon"]');
    setMeta('fulfillment_hint', hasFull ? 'Mercado Envíos Full' : pickText(['.ui-pdp-media__title'], 100));
  } else if (site === 'analytics') {
    setMeta('analytics_source', analyticsHost);
    title = pickText(['h1', 'h2', '.page-title'], 300);
    priceText = pickText(['[class*="price"]', '[class*="avg-price"]'], 120);
    const summaryCells = Array.from(document.querySelectorAll('table tr, [class*="kpi"], [class*="metric"], [class*="summary"]'))
      .map((el) => cleanText(el.textContent || '', 80))
      .filter(Boolean)
      .slice(0, 4);
    setMeta('analytics_summary', summaryCells.join(' ; '));
  }

  // Detect optional analytics browser overlays even on marketplace pages.
  if (!metadata.analytics_source) {
    const overlay = detectAnalyticsOverlay();
    if (overlay) {
      setMeta('analytics_source', overlay.source);
      if (overlay.summary && !metadata.analytics_summary) {
        setMeta('analytics_summary', overlay.summary);
      }
    }
  }

  if (!title) {
    title = pickText(['h1', '[data-widget="webProductHeading"] h1', '#productTitle', '.title-text'], 300) || cleanText(document.title, 300);
  }
  if (!priceText) {
    priceText = pickText(
      ['[data-widget="webPrice"] span', '.price-text', '.a-price .a-offscreen', '.andes-money-amount__fraction', '[class*="price"]'],
      120
    );
  }

  const images = Array.from(document.querySelectorAll('img'))
    .map((img) => img.currentSrc || img.src || '')
    .filter(
      (src) =>
        /^https:\/\//i.test(src) &&
        !/avatar|icon|logo|sprite|pixel|spacer/i.test(src) &&
        !/[?&#](?:[a-z0-9_.-]*(?:token|secret|password|authorization|session|cookie)[a-z0-9_.-]*)=/i.test(src)
    )
    .filter((src, idx, arr) => arr.indexOf(src) === idx)
    .slice(0, 12);

  const payload = {
    schema: 'phone-lab-companion-capture-v1',
    site,
    url: href,
    title,
    price_text: priceText,
    images,
    observed_at: new Date().toISOString(),
  };
  if (Object.keys(metadata).length > 0) {
    payload.metadata = metadata;
  }
  return payload;
})();
