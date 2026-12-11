import {createRequire} from 'node:module';

// The schema converter inspects existing v3 definitions using this enum. Resolve
// the enum at build time from the converter's installed Zod, without bundling its
// parser and constructors. Other v3 imports still use the normal package.
export const zodV3SchemaKind = {
  name: 'zod-v3-schema-kind',
  setup(builder) {
    builder.onResolve({filter: /^zod\/v3$/}, args => {
      if (!/[\\/]node_modules[\\/]zod-to-json-schema[\\/]dist[\\/]esm[\\/]/.test(args.importer)) return;
      const require = createRequire(args.importer);
      return {path: require.resolve(args.path), namespace: 'zod-v3-schema-kind'};
    });
    builder.onLoad({filter: /.*/, namespace: 'zod-v3-schema-kind'}, args => {
      const require = createRequire(import.meta.url);
      const {ZodFirstPartyTypeKind} = require(args.path);
      if (ZodFirstPartyTypeKind?.ZodObject !== 'ZodObject') throw Error('Invalid Zod v3 schema kind enum');
      return {contents: 'export const ZodFirstPartyTypeKind = ' + JSON.stringify(ZodFirstPartyTypeKind)};
    });
  },
};
