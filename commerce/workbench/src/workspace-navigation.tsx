import {labels, navigation, sectionFor} from './navigation';
import {PRIMARY_HUB_ROUTES} from './hub-subtabs';
import {Icon} from './ui';

/** One place for business destinations; absorbed routes move into in-page HubSubTabs and a collapsed secondary drawer. */
export function WorkspaceNavigation({route, select}:{route:string;select:(route:string)=>void}) {
  const leaf=route.replace('old:','');
  const destination=navigation.find(item=>item.items.includes(leaf));
  if(!destination||destination.items.length<2)return null;
  // Intelligence consolidates its two pages directly via top-of-page HubSubTabs, keeping the sidebar clean.
  if(!destination.sections){
    const visible=destination.items.filter(id=>PRIMARY_HUB_ROUTES.has(id));
    if(visible.length<2)return null;
    return <nav className="r-workspace-navigation" aria-label={`${destination.label}页面`}>
      {visible.map(id=><button type="button" key={id} className="r-workspace-link" aria-current={leaf===id?'page':undefined} onClick={()=>select(id)}>{labels[id]}</button>)}
    </nav>;
  }
  const link=(id:string)=><button type="button" key={id} className="r-workspace-link" aria-current={leaf===id?'page':undefined} onClick={()=>select(id)}>{labels[id]}</button>;
  const activeSection=sectionFor(leaf)?.id;
  return <nav className="r-workspace-navigation" aria-label={`${destination.label}页面`}>
    {destination.sections.map(section=>{
      const all=[...section.primary,...section.secondary];
      const primary=all.filter(id=>PRIMARY_HUB_ROUTES.has(id));
      const secondary=all.filter(id=>!PRIMARY_HUB_ROUTES.has(id));
      const secondaryActive=secondary.includes(leaf);
      return <details key={section.id} open={activeSection===section.id}>
        <summary><span>{section.label}</span><Icon name="chevronDown"/></summary>
        <div>
          {primary.map(link)}
          {secondary.length>0&&<details className="r-workspace-more" open={secondaryActive}>
            <summary><span>延伸与旧版入口（{secondary.length}）</span><Icon name="chevronDown"/></summary>
            <div>{secondary.map(link)}</div>
          </details>}
        </div>
      </details>;
    })}
  </nav>;
}

export function CompactPageNavigation({route,select}:{route:string;select:(route:string)=>void}) {
  const leaf=route.replace('old:','');
  const destination=navigation.find(item=>item.items.includes(leaf));
  if(!destination||destination.items.length<2)return null;
  return <div className="r-compact-page-navigation"><label htmlFor="workspace-page">当前页面</label><select id="workspace-page" value={leaf} onChange={event=>select(event.target.value)}>
    {destination.sections?destination.sections.map(section=><optgroup key={section.id} label={section.label}>{[...section.primary,...section.secondary].map(id=><option key={id} value={id}>{labels[id]}</option>)}</optgroup>):destination.items.map(id=><option key={id} value={id}>{labels[id]}</option>)}
  </select></div>;
}
