import * as react from 'react';
import * as jsxRuntime from 'react/jsx-runtime';
import * as api from './api';
import * as ui from './ui';
import { embeddedDocument } from './embedded-document';
import type { SystemPageExports as Pages } from './system-pages';

declare const __SYSTEM_PAGES_SHA256__: string;
declare global {
  interface Window {
    CommerceSystemPages?: Pages;
    CommerceSystemRuntime?: {'react':typeof react; 'react/jsx-runtime':typeof jsxRuntime; './api':typeof api; './ui':typeof ui};
  }
}

let pending: Promise<Pages> | undefined;

async function loadPages(): Promise<Pages> {
  const source = await embeddedDocument('inline:system-pages');
  const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(source));
  const encoded = Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('');
  if (encoded !== __SYSTEM_PAGES_SHA256__) throw Error('system_pages_version_changed');

  // Both hosts use the same verified build, with the mounted shell's runtime.
  const script = document.createElement('script');
  script.text = source;
  window.CommerceSystemRuntime = {'react':react, 'react/jsx-runtime':jsxRuntime, './api':api, './ui':ui};
  try {
    document.head.append(script);
    const pages = window.CommerceSystemPages;
    if (!pages) throw Error('system_pages_unavailable');
    return pages;
  } finally {
    delete window.CommerceSystemRuntime;
    delete window.CommerceSystemPages;
    script.remove();
  }
}

export function SystemPages({active, children}:{active:boolean;children:(pages:Pages)=>react.ReactNode}) {
  const [pages,setPages]=react.useState<Pages>();
  const [error,setError]=react.useState<string>();
  const [attempt,setAttempt]=react.useState(0);
  react.useEffect(()=>{
    let live=true;
    pending ??= loadPages().catch(error=>{pending=undefined;throw error;});
    void pending.then(value=>{if(live)setPages(value);},error=>{if(live)setError(error.message);});
    return ()=>{live=false;};
  },[attempt]);
  if(pages)return children(pages);
  if(!active)return null;
  if(error==='system_pages_version_changed')return <ui.ErrorNotice>工作台版本已变化，请重新打开工作台。</ui.ErrorNotice>;
  if(error)return <><ui.ErrorNotice>系统页面读取失败。</ui.ErrorNotice><ui.Button onClick={()=>{setError(undefined);setAttempt(value=>value+1);}}>重试加载</ui.Button></>;
  return <ui.Empty>正在加载系统页面…</ui.Empty>;
}
