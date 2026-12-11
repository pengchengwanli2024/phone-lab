/* Skill workspace UI; mounts custom extensions directly via CommerceUI. */
window.CommerceSkills=({api,repaint,isActive})=>{
 const ui=window.CommerceUI;
 const extensions=window.CommerceExtensions?.({api,repaint,isActive});
 async function enter(){if(extensions)await extensions.enter()}
 function view(){return `<nav class="form-actions" aria-label="能力库来源">${extensions?ui.button({label:'我的能力与自动化',attrs:{'data-skill-library':'custom','aria-pressed':'true'}}):''}</nav>${extensions?extensions.view():ui.empty('能力模块未加载。')}`}
 document.addEventListener('click',async ev=>{const b=ev.target.closest('[data-skill-library]');if(!b||!isActive())return;ev.preventDefault();ev.stopImmediatePropagation();await enter()});
 async function openRun(id){await extensions?.openRun(id)}
 return {view,enter,openRun};
};
