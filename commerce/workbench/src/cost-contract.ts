export const costFields = [
  {
    key: 'currency',
    label: '测算币种',
    kind: 'currency',
  },
  {
    key: 'price',
    label: '单件售价',
    kind: 'money',
    minimum: 0.01,
    maximum: 1000000000000,
  },
  {
    key: 'purchase_cost',
    label: '采购成本',
    kind: 'money',
    minimum: 0,
    maximum: 1000000000000,
  },
  {
    key: 'domestic_shipping',
    label: '国内运费',
    kind: 'money',
    minimum: 0,
    maximum: 1000000000000,
  },
  {
    key: 'packaging',
    label: '包装成本',
    kind: 'money',
    minimum: 0,
    maximum: 1000000000000,
  },
  {
    key: 'fulfillment_cost',
    label: '履约费用',
    kind: 'money',
    minimum: 0,
    maximum: 1000000000000,
  },
  {
    key: 'electronic_fee',
    label: '其他固定费用',
    kind: 'money',
    minimum: 0,
    maximum: 1000000000000,
  },
  {
    key: 'commission_rate',
    label: '平台佣金率',
    kind: 'rate',
    minimum: 0,
    maximum: 1,
  },
  {
    key: 'payment_rate',
    label: '支付费率',
    kind: 'rate',
    minimum: 0,
    maximum: 1,
  },
  {
    key: 'return_rate',
    label: '退货预留比例',
    kind: 'rate',
    minimum: 0,
    maximum: 1,
  },
  {
    key: 'ad_rate',
    label: '广告费用比例',
    kind: 'rate',
    minimum: 0,
    maximum: 1,
  },
] as const;

export type CostFieldKey = typeof costFields[number]['key'];
export type CostField = typeof costFields[number];
export const currencies = ['CNY', 'USD', 'RUB', 'EUR', 'GBP', 'JPY', 'SGD', 'MXN', 'BRL', 'AED', 'SAR', 'TRY', 'ZAR', 'NGN', 'KES', 'ETB'] as const;
export const costFieldByKey = Object.fromEntries(costFields.map(field => [field.key, field])) as Record<CostFieldKey, CostField>;
