"""Shared workspace header and navigation for all application views."""
from html import escape

NAV_ITEMS = (
    ("yandex", "＋", "Добавить книги"),
    ("downloads", "⇩", "Загрузки"),
    ("users", "♙", "Пользователи"),
    ("settings", "⚙", "Настройки"),
)


def workspace_start(active=None):
    standalone=active=="users"
    title="Пользователи" if standalone else "Добавить книги"
    description="Управление локальными аккаунтами и сеансами." if standalone else "Выберите произведение и формат."
    parts=[f'<div class="workspace"><header class="appheader"><a class="brand" href="/"><span aria-hidden="true">▤</span> YaBooks <small>Downloader</small></a><details class="accountmenu"><summary><span aria-hidden="true">♙</span><span id="accountname">Аккаунт</span><span aria-hidden="true">⌄</span></summary><div class="accountpopup"><a href="/api/v1/health">Состояние API</a><button id="logout" type="button">Выйти</button></div></details></header>',
           '<div class="layout"><nav aria-label="Разделы"><small class="navlabel">БИБЛИОТЕКА</small>']
    for key, icon, label in NAV_ITEMS:
        if key=="users":
            parts.append('<small class="navlabel">УПРАВЛЕНИЕ</small>')
            attrs='aria-current="page"' if standalone else 'hidden'
            parts.append(f'<a id="userslink" href="/users" {attrs}><span aria-hidden="true">{icon}</span> {label}</a>')
        elif standalone:
            parts.append(f'<a href="/#{key}"><span aria-hidden="true">{icon}</span> {label}</a>')
        else:
            parts.append(f'<button type="button" data-tab="{key}"><span aria-hidden="true">{icon}</span> {label}</button>')
    parts.append(f'</nav><div class="maincolumn"><div class="toolbar"><div><h2 id="pagetitle">{escape(title)}</h2><p id="pagedesc" class="muted">{escape(description)}</p></div></div>')
    return "\n".join(parts)+"\n"


UI_CSS = """
:root{color-scheme:light dark;--app-bg:light-dark(#f4f6fa,#10151e);--app-panel:light-dark(#fff,#1b2432);--app-line:light-dark(#dce3ed,#334155);--app-text:light-dark(#182436,#e7edf7);--app-muted:light-dark(#607087,#a8b6ca);--app-accent:light-dark(#245ecb,#91baff);--app-onaccent:light-dark(#fff,#14213b);font-family:system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
body{background:var(--app-bg);color:var(--app-text)}
body:has(.appheader){max-width:1480px;margin:0 auto;padding:0 24px}
body:has(.appheader)>h1,body:has(.appheader)>small{display:none}
.workspace{--line:var(--app-line);--panel:var(--app-panel);--muted:light-dark(#f0f3f8,#222e3e);--accent:var(--app-accent)}
.workspace .appheader{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:14px 0;border-bottom:1px solid var(--line);margin-bottom:20px;min-height:44px}
.workspace .brand{display:flex;align-items:center;gap:9px;font-weight:750;font-size:21px;text-decoration:none;color:inherit;min-width:0}
.workspace .brand>span{display:grid;place-items:center;background:var(--accent);color:var(--app-onaccent);width:36px;height:36px;border-radius:10px;font-size:20px;flex:none}
.workspace .brand small{font-size:12px;font-weight:500;opacity:.7}
.workspace .accountmenu{position:relative;max-width:min(48%,300px);margin:0;z-index:5}
.workspace .accountmenu>summary{list-style:none;display:flex;align-items:center;gap:8px;min-height:44px;padding:0 12px;border:1px solid var(--line);border-radius:10px;background:var(--panel);box-sizing:border-box}
.workspace .accountmenu>summary::-webkit-details-marker{display:none}
.workspace #accountname{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.workspace .accountpopup{position:absolute;right:0;top:calc(100% + 6px);min-width:180px;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:6px;box-shadow:0 10px 24px #0002;display:grid;gap:4px}
.workspace .accountmenu:not([open]) .accountpopup{display:none}
.workspace .accountpopup a,.workspace .accountpopup button{font:inherit;text-align:left;text-decoration:none;color:inherit;padding:12px;min-height:44px;box-sizing:border-box;border:0;border-radius:7px;margin:0;background:transparent}
.workspace .accountpopup a:hover,.workspace .accountpopup button:hover{background:var(--muted)}
.workspace .maincolumn{min-width:0}
.workspace .source-divider{border:0;border-top:1px solid var(--line);margin:18px 0}
.workspace .yandex-search-card{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:10px 12px;margin:6px 0;border:1px solid var(--line);border-radius:10px}.workspace .yandex-search-card>div{min-width:0;flex:1}.workspace .yandex-search-cover{position:relative;display:grid;place-items:center;flex:0 0 64px;width:64px;height:96px;border-radius:6px;overflow:hidden;background:var(--panel);border:1px solid var(--line);font-size:24px;color:var(--muted)}.workspace .yandex-search-cover img{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;background:var(--panel)}.workspace .yandex-search-card>.yandex-search-actions{display:flex;flex:0 0 auto;align-items:center;gap:8px;flex-wrap:wrap}.workspace .yandex-search-group{margin:14px 0}.workspace .yandex-search-group h4{margin:10px 0 6px;font-size:.95rem}.workspace .yandex-search-card strong{overflow-wrap:anywhere}.workspace .yandex-search-card p{margin:4px 0}.workspace .yandex-search-card button,.workspace .yandex-search-card a{flex:none}@media(max-width:480px){.workspace .yandex-search-card{display:grid;grid-template-columns:52px minmax(0,1fr);gap:8px}.workspace .yandex-search-cover{width:52px;height:78px;grid-row:1 / 3}.workspace .yandex-search-card>.yandex-search-actions{grid-column:2;justify-content:flex-start}.workspace .yandex-search-card>.yandex-search-actions button{max-width:100%;white-space:normal}}
.workspace .toolbar{margin:0 0 16px;padding:0;border:0;min-height:54px}
.workspace .toolbar h2{font-size:26px;letter-spacing:-.4px}
.workspace .toolbar p{color:var(--app-muted);opacity:1}
.workspace nav{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:8px;gap:5px}
.workspace nav button,.workspace nav a{min-height:46px;font-weight:550;white-space:normal}
.workspace nav button:hover:not(:disabled),.workspace nav a:hover{background:var(--muted)}
.workspace nav [aria-current="page"],.workspace nav [aria-current="page"]:hover{background:var(--accent)!important;color:var(--app-onaccent)}
.workspace .sectiontabs{display:flex;gap:6px;flex-wrap:wrap;border:1px solid var(--line);background:var(--panel);padding:5px;border-radius:12px;margin:0 0 14px}
.workspace .sectiontabs button{flex:1 1 125px;margin:0;border:0;min-height:44px;border-radius:8px;background:transparent;font-weight:550}
.workspace .sectiontabs button[aria-current="page"]{background:var(--accent);color:var(--app-onaccent)}
.workspace section,.workspace .panel{border-radius:14px;padding:20px;box-shadow:0 1px 2px #00000008}
.workspace .primary,.workspace .downloadbutton{color:var(--app-onaccent)}
.workspace input,.workspace select,.workspace button{min-height:44px}
.workspace input[type=checkbox],.workspace input[type=radio]{min-height:0;accent-color:var(--accent)}
.workspace .fieldgrid .widefield{grid-column:1/-1}
.workspace fieldset{min-width:0}
.workspace #jobs .jobcard{border-radius:14px;border:1px solid var(--line);padding:16px}
.workspace .jobtitle{font-size:1.12rem;line-height:1.35}
.workspace .jobactions{flex-wrap:wrap;gap:8px}
.workspace .downloadbutton{min-height:44px;display:inline-flex;align-items:center;box-sizing:border-box}
.workspace .settings-index{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 12px}
.workspace .settings-index button{font-size:.87rem;margin:0;flex:1 1 112px}
.workspace .settings-index button[aria-pressed="true"]{background:var(--accent);color:var(--app-onaccent)}
.workspace #jobsummary{grid-template-columns:repeat(6,minmax(0,1fr))}
@media(max-width:1050px){.workspace #jobsummary{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:390px){.workspace #jobsummary{grid-template-columns:repeat(2,minmax(0,1fr))}}
.workspace #tab-settings>section{scroll-margin-top:12px}
.workspace #tab-settings>section>details>summary{min-height:36px;display:flex;align-items:center;gap:8px;font-weight:650}
.workspace #tab-settings>section>details>summary::before{content:'›';font-size:1.25em;transition:transform .15s}
.workspace #tab-settings>section>details[open]>summary::before{transform:rotate(90deg)}
.workspace #tab-settings>section>details>summary::-webkit-details-marker{display:none}
#ya-dialog{box-sizing:border-box;width:min(460px,calc(100vw - 28px));max-height:85dvh;overflow:auto;background:var(--app-panel);color:var(--app-text);border:1px solid var(--app-line);border-radius:16px;padding:22px;box-shadow:0 18px 60px #0004}
#ya-dialog::backdrop{background:#07101db3}
#ya-dialog h2{font-size:20px;margin:0 0 12px}
#ya-dialog p{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.5;margin:0 0 20px}
#ya-dialog .dialog-actions{display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap}
#ya-dialog button,.ya-toast button{font:inherit;color:inherit;background:var(--app-panel);border:1px solid var(--app-line);border-radius:9px;min-height:44px;margin:0;padding:9px 14px;cursor:pointer}
#ya-dialog #ya-dialog-accept{background:var(--app-accent);color:var(--app-onaccent);border-color:transparent}
#ya-dialog[data-danger="true"] #ya-dialog-accept{background:#b91c1c;color:white}
#ya-dialog button:focus-visible,.ya-toast button:focus-visible{outline:2px solid var(--app-accent);outline-offset:3px}
#ya-toasts{position:fixed;right:18px;bottom:18px;width:min(380px,calc(100vw - 36px));display:grid;gap:8px;z-index:100;pointer-events:none}
.ya-toast{pointer-events:auto;background:var(--app-panel);border:1px solid var(--app-line);border-left:4px solid var(--app-accent);border-radius:12px;box-shadow:0 8px 26px #0003;padding:10px 12px;display:flex;align-items:flex-start;gap:10px;color:var(--app-text);font-size:.92rem}
.ya-toast[data-kind="success"]{border-left-color:#16a34a}.ya-toast[data-kind="error"]{border-left-color:#dc2626}
.ya-toast>span{flex:1;min-width:0;overflow-wrap:anywhere;padding-top:6px}
.ya-toast button{padding:0 10px;flex:none}
@media(max-width:740px){
 body:has(.appheader){padding:0 12px;margin:0 auto}
 .workspace .appheader{margin-bottom:10px;padding:10px 0}
 .workspace .brand small{display:none}
 .workspace .layout{display:block}
 .workspace nav{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));position:static;margin-bottom:16px;padding:5px;gap:4px}
 .workspace nav button,.workspace nav a{width:100%;padding:9px;justify-content:center;text-align:center;font-size:.88rem}
 .workspace .toolbar h2{font-size:22px}
 .workspace .toolbar{min-height:0;margin-bottom:12px}
 .workspace section,.workspace .panel{padding:12px}
 .workspace input:not([type=checkbox]):not([type=radio]),.workspace select{font-size:16px;min-width:0}
 .workspace .fieldgrid{grid-template-columns:minmax(0,1fr)}
 .workspace #jobs .jobcard{padding:10px;gap:10px}
 .workspace .sectiontabs button{flex:1 1 90px;font-size:.86rem;padding:8px 5px}
 .workspace .jobactions>*{flex:1 1 auto;justify-content:center;text-align:center}
 #ya-dialog{padding:16px}
 #ya-dialog .dialog-actions button{flex:1 1 110px}
 #ya-toasts{bottom:max(10px,env(safe-area-inset-bottom));right:10px;width:calc(100vw - 20px)}
}
/* Compact desktop controls; preserve comfortable touch targets. */
@media(min-width:741px) and (hover:hover) and (pointer:fine){
 .workspace button,.workspace select,.workspace input:not([type=checkbox]):not([type=radio]){min-height:34px;padding:6px 10px;font-size:.88rem}
 .workspace nav button,.workspace nav a{min-height:38px;padding:8px 10px;font-size:.9rem}
 .workspace nav{padding:6px;gap:3px}
 .workspace .accountmenu>summary{min-height:36px;padding:0 10px}
 .workspace .accountpopup a,.workspace .accountpopup button{min-height:34px;padding:7px 10px}
 .workspace .sectiontabs{gap:4px;padding:4px;margin-bottom:10px}
 .workspace .sectiontabs button{min-height:34px;padding:5px 10px;font-size:.86rem}
 .workspace .settings-index button{flex:1 1 98px}
 .workspace .jobactions{gap:6px}
 .workspace .downloadbutton{min-height:34px;padding:6px 10px;font-size:.88rem}
 .workspace #jobsummary{gap:6px;margin:6px 0 10px}
 .workspace #jobsummary .stat{min-height:48px;padding:6px 9px}
 .workspace #jobsummary .stat strong{font-size:1.15rem;line-height:1.2}
 .workspace #jobsummary .stat span{font-size:.77rem}
 .workspace .folderrow{min-height:34px;padding:6px 9px}
 #ya-dialog button,.ya-toast button{min-height:34px;padding:6px 12px;font-size:.88rem}
}
@media(max-width:740px),(pointer:coarse){
 .workspace button,.workspace select,.workspace .downloadbutton{min-height:44px}
}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{scroll-behavior:auto!important;transition:none!important}}
"""

UI_JS = r"""
(()=> {
 let dialog=null,pending=false,toastRoot=null,lastToast=null;
 function element(tag,id,text){const el=document.createElement(tag);if(id)el.id=id;if(text!==undefined)el.textContent=text;return el}
 function ensureDialog(){
  if(dialog)return dialog;
  dialog=element('dialog','ya-dialog');
  dialog.setAttribute('aria-labelledby','ya-dialog-title');dialog.setAttribute('aria-describedby','ya-dialog-message');
  const title=element('h2','ya-dialog-title'),message=element('p','ya-dialog-message'),actions=element('div');
  actions.className='dialog-actions';
  const cancel=element('button','ya-dialog-cancel','Отмена'),accept=element('button','ya-dialog-accept','Продолжить');
  cancel.type=accept.type='button';actions.append(cancel,accept);dialog.append(title,message,actions);document.body.append(dialog);return dialog;
 }
 async function ask(message,options={}){
  if(pending)return false;
  const d=ensureDialog(),previous=document.activeElement,title=d.querySelector('#ya-dialog-title'),body=d.querySelector('#ya-dialog-message'),cancel=d.querySelector('#ya-dialog-cancel'),accept=d.querySelector('#ya-dialog-accept');
  title.textContent=options.title||'Подтверждение';body.textContent=String(message);accept.textContent=options.accept||'Продолжить';d.dataset.danger=String(Boolean(options.danger));
  pending=true;
  return new Promise(resolve=>{
   let accepted=false;
   cancel.onclick=()=>d.close();
   accept.onclick=()=>{accepted=true;d.close()};
   function done(){pending=false;cancel.onclick=accept.onclick=null;if(previous?.isConnected)previous.focus();resolve(accepted)}
   d.addEventListener('close',done,{once:true});
   try{d.showModal();cancel.focus()}catch{d.removeEventListener('close',done);done()}
  });
 }
 function notify(message,kind='info'){
  const value=String(message||'');if(!value)return;
  if(!toastRoot){toastRoot=element('div','ya-toasts');toastRoot.setAttribute('aria-live','polite');toastRoot.setAttribute('aria-atomic','false');document.body.append(toastRoot)}
  if(lastToast?.isConnected&&lastToast.dataset.message===value&&lastToast.dataset.kind===kind)return;
  const item=element('div');item.className='ya-toast';item.dataset.kind=kind;item.dataset.message=value;
  const content=element('span',null,value),close=element('button',null,'×');close.type='button';close.setAttribute('aria-label','Закрыть уведомление');close.onclick=()=>item.remove();item.append(content,close);toastRoot.append(item);lastToast=item;
  while(toastRoot.children.length>3)toastRoot.firstElementChild.remove();
  if(kind!=='error')setTimeout(()=>item.remove(),5500);
 }
 function status(id,message,kind='info'){const node=document.getElementById(id);if(node)node.textContent=message;notify(message,kind)}
 window.YaUI={ask,notify,status};
 document.addEventListener('click',e=>{const menu=document.querySelector('.accountmenu[open]');if(menu&&!menu.contains(e.target))menu.open=false});
 document.addEventListener('keydown',e=>{if(e.key==='Escape'){const menu=document.querySelector('.accountmenu[open]');if(menu&&!pending){menu.open=false;menu.querySelector('summary')?.focus()}}});
})();
"""
