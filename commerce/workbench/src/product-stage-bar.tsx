import {Icon} from './ui';

export const PRODUCT_FLOW_STAGES = [
  {id:'discovery',step:'1',label:'选品管线',route:'pipeline',matches:['pipeline','pilots','research','insights','decisions']},
  {id:'product',step:'2',label:'商品建档',route:'workspace',matches:['workspace','workflow']},
  {id:'cost',step:'3',label:'成本测算',route:'operations',matches:['operations']},
  {id:'creative',step:'4',label:'创意素材',route:'creative',matches:['creative']},
  {id:'listing',step:'5',label:'上架准备',route:'listing',matches:['listing','ozon-wizard']},
] as const;

export function ProductStageBar({route,caseId,select}:{route:string;caseId?:string;select:(route:string)=>void}) {
  const currentIndex=PRODUCT_FLOW_STAGES.findIndex(stage=>(stage.matches as readonly string[]).includes(route));
  if(currentIndex<0)return null;
  return <nav className="r-stage-ribbon" aria-label="单品推进主流程">
    <ol>
      {PRODUCT_FLOW_STAGES.map((stage,index)=>{
        const active=index===currentIndex,done=index<currentIndex;
        return <li key={stage.id} className={active?'is-active':done?'is-past':''}>
          <button type="button" aria-current={active?'step':undefined} onClick={()=>select(stage.route)}>
            <span className="r-stage-step-num" aria-hidden="true">{stage.step}</span>
            <span>{stage.label}</span>
          </button>
          {index<PRODUCT_FLOW_STAGES.length-1&&<span className="r-stage-sep" aria-hidden="true"><Icon name="arrowRight"/></span>}
        </li>;
      })}
    </ol>
    {caseId&&<span className="r-stage-context" title={caseId}>当前商品 #{caseId.slice(0,8)}</span>}
  </nav>;
}
