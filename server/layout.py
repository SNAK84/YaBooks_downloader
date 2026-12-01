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
    parts=[f'<div class="workspace"><header class="appheader"><a class="brand" href="/"><span aria-hidden="true">▤</span> YaBooks <small>Downloader</small></a><details class="accountmenu"><summary title="Меню аккаунта"><span class="accountavatar"><svg aria-hidden="true" focusable="false" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="8" r="3.5"/><path d="M5 20v-1a7 7 0 0 1 14 0v1"/></svg></span><span id="accountname">Аккаунт</span><svg class="accountchevron" aria-hidden="true" focusable="false" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg></summary><div class="accountpopup"><a href="/api/v1/health"><svg aria-hidden="true" focusable="false" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12h4l3-7 4 14 3-7h4"/></svg><span>Состояние API</span></a><button id="logout" type="button"><svg aria-hidden="true" focusable="false" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M10 17l5-5-5-5M15 12H3M14 4h5a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-5"/></svg><span>Выйти</span></button></div></details></header>',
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
:root{
 color-scheme:light dark;
 --app-bg:light-dark(#f1f5f9,#0d1522);
 --app-panel:light-dark(#ffffff,#192537);
 --app-raised:light-dark(#eaf0f8,#25354b);
 --app-field:light-dark(#f8fafc,#111c2c);
 --app-line:light-dark(#cbd5e1,#3d5069);
 --app-control-line:light-dark(#8291a6,#667b95);
 --app-text:light-dark(#172437,#eef3fb);
 --app-muted:light-dark(#465971,#bac9dc);
 --app-placeholder:light-dark(#54657a,#a3b4ca);
 --app-accent:light-dark(#245ac4,#92baff);
 --app-accent-hover:light-dark(#1949a8,#afccff);
 --app-onaccent:light-dark(#ffffff,#10203b);
 --app-danger:light-dark(#a51c30,#ffb4bc);
 --app-success:light-dark(#166534,#86efac);
 --app-warning:light-dark(#92400e,#fcd69a);
 font-family:system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
 font-size:16px
}
body{background:var(--app-bg);color:var(--app-text)}
body:has(.appheader){max-width:1480px;margin:0 auto;padding:0 24px}
body:has(.appheader)>h1,body:has(.appheader)>small{display:none}
.workspace{--line:var(--app-line);--panel:var(--app-panel);--muted:var(--app-raised);--accent:var(--app-accent);font-size:15px;line-height:1.55}
.workspace .appheader{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:14px 0;border-bottom:1px solid var(--line);margin-bottom:20px;min-height:44px}
.workspace .brand{display:flex;align-items:center;gap:9px;font-weight:750;font-size:21px;text-decoration:none;color:inherit;min-width:0}
.workspace .brand>span{display:grid;place-items:center;background:var(--accent);color:var(--app-onaccent);width:36px;height:36px;border-radius:10px;font-size:20px;flex:none}
.workspace .brand small{font-size:13px;font-weight:500;color:var(--app-muted);opacity:1}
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
.workspace .yandex-search-card{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:10px 12px;margin:6px 0;border:1px solid var(--line);border-radius:10px}.workspace .yandex-search-card>div{min-width:0;flex:1}.workspace .yandex-search-cover{position:relative;display:grid;place-items:center;flex:0 0 64px;width:64px;height:96px;border-radius:6px;overflow:hidden;background:var(--panel);border:1px solid var(--line);font-size:24px;color:var(--app-muted)}.workspace .yandex-search-cover img{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;background:var(--panel)}.workspace .yandex-search-card>.yandex-search-actions{display:flex;flex:0 0 auto;align-items:center;gap:8px;flex-wrap:wrap}.workspace .yandex-search-group{margin:14px 0}.workspace .yandex-search-group h4{margin:10px 0 6px;font-size:.95rem}.workspace .yandex-search-card strong{overflow-wrap:anywhere}.workspace .yandex-search-card p{margin:4px 0}.workspace .yandex-search-card button,.workspace .yandex-search-card a{flex:none}@media(max-width:480px){.workspace .yandex-search-card{display:grid;grid-template-columns:52px minmax(0,1fr);gap:8px}.workspace .yandex-search-cover{width:52px;height:78px;grid-row:1 / 3}.workspace .yandex-search-card>.yandex-search-actions{grid-column:2;justify-content:flex-start}.workspace .yandex-search-card>.yandex-search-actions button{max-width:100%;white-space:normal}}
.workspace .toolbar{margin:0 0 16px;padding:0;border:0;min-height:54px}
.workspace .toolbar h2{font-size:28px;letter-spacing:-.45px;line-height:1.25}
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
 .workspace button,.workspace select,.workspace input:not([type=checkbox]):not([type=radio]){min-height:38px;padding:7px 12px;font-size:.9375rem}
 .workspace nav button,.workspace nav a{min-height:42px;padding:9px 11px;font-size:.9375rem}
 .workspace nav{padding:6px;gap:3px}
 .workspace .accountmenu>summary{min-height:40px;padding:0 12px}
 .workspace .accountpopup a,.workspace .accountpopup button{min-height:38px;padding:8px 12px}
 .workspace .sectiontabs{gap:4px;padding:4px;margin-bottom:10px}
 .workspace .sectiontabs button{min-height:38px;padding:7px 12px;font-size:.9375rem}
 .workspace .settings-index button{flex:1 1 98px}
 .workspace .jobactions{gap:6px}
 .workspace .downloadbutton{min-height:38px;padding:7px 12px;font-size:.9375rem}
 .workspace #jobsummary{gap:6px;margin:6px 0 10px}
 .workspace #jobsummary .stat{min-height:48px;padding:6px 9px}
 .workspace #jobsummary .stat strong{font-size:1.15rem;line-height:1.2}
 .workspace #jobsummary .stat span{font-size:.85rem}
 .workspace .folderrow{min-height:38px;padding:7px 10px}
 #ya-dialog button,.ya-toast button{min-height:38px;padding:7px 12px;font-size:.9375rem}
}
@media(max-width:740px),(pointer:coarse){
 .workspace button,.workspace select,.workspace .downloadbutton{min-height:44px}
}
/* Shared theme finishing rules: separate surfaces and controls, keep touch
   targets comfortable, never use opacity to lower readable text contrast. */
body:has(.workspace){max-width:1480px;margin:0 auto;padding:0 24px}
.workspace .layout{grid-template-columns:220px minmax(0,1fr);gap:24px}
.workspace .muted,.workspace small,.workspace .navlabel{color:var(--app-muted);opacity:1}
.workspace .muted{font-size:.9rem}
.workspace h3{font-size:1.25rem;line-height:1.35;margin:0 0 12px}
.workspace h4{font-size:1rem;line-height:1.4}
.workspace label{font-size:.9375rem;font-weight:500;margin:12px 0 6px}
.workspace .step{margin:18px 0 10px;padding-top:14px}
.workspace .inputrow,.workspace .submitrow{gap:8px}
.workspace .inputrow button,.workspace .submitrow button{margin:0}
.workspace input:not([type=checkbox]):not([type=radio]),.workspace select,
body:not(:has(.workspace)) input:not([type=checkbox]):not([type=radio]){
 background:var(--app-field);color:var(--app-text);border-color:var(--app-control-line);
 line-height:1.4
}
.workspace input::placeholder,body:not(:has(.workspace)) input::placeholder{color:var(--app-placeholder);opacity:1}
.workspace input[type=checkbox],.workspace input[type=radio]{
 width:18px;height:18px;margin:0 5px 0 0;vertical-align:middle;accent-color:var(--accent);cursor:pointer
}
.workspace button:not(nav button):not(.sectiontabs button):not(.accountpopup button):not(.primary):not(.subtle):not(.folderrow):not(.stat):not([aria-current]):not([aria-pressed]),#ya-dialog button,.ya-toast button{
 background:var(--app-raised);border-color:var(--app-control-line)
}
.workspace button:not(nav button):not(.sectiontabs button):not(.accountpopup button):not(.primary):not(.subtle):not(.folderrow):not(.stat):not([aria-current]):not([aria-pressed]):hover:not(:disabled){
 border-color:var(--accent)
}
.workspace nav button:not([aria-current]),.workspace .sectiontabs button:not([aria-current]),.workspace .accountpopup button:not([aria-current]){background:transparent}
.workspace nav button:not([aria-current]):hover:not(:disabled),.workspace .sectiontabs button:not([aria-current]):hover:not(:disabled),.workspace .accountpopup button:hover:not(:disabled){background:var(--app-raised)}
.workspace .primary,.workspace .downloadbutton,.workspace nav [aria-current="page"],.workspace .sectiontabs button[aria-current="page"],.workspace .settings-index button[aria-pressed="true"]{
 background:var(--app-accent);color:var(--app-onaccent);border-color:transparent;font-weight:600
}
.workspace .primary:hover:not(:disabled),.workspace .downloadbutton:hover,.workspace nav [aria-current="page"]:hover,.workspace .sectiontabs button[aria-current="page"]:hover{
 background:var(--app-accent-hover)!important;color:var(--app-onaccent)
}
.workspace button:disabled,.workspace input:disabled,.workspace select:disabled{opacity:.55;cursor:not-allowed}
.workspace :is(button,input,select,a,summary):focus-visible,body:not(:has(.workspace)) :is(button,input,a):focus-visible{
 outline:2px solid var(--app-accent);outline-offset:3px
}
.workspace .danger{color:var(--app-danger)}
.workspace a:not(.brand):not(.downloadbutton):not([aria-current="page"]):not(.accountpopup a):not(nav a){color:var(--accent)}
.workspace .advanced summary,.workspace .stat span,.workspace .jobtechgrid dt,.workspace .audioresultmetric small,.workspace .audioresultmetric span,.workspace .folderrow small{color:var(--app-muted);opacity:1}
.workspace .submitrow label{font-size:.9rem;line-height:1.5}
.workspace .status[data-state="completed"]{color:var(--app-success)}
.workspace .status[data-state="failed"],.workspace .status[data-state="canceled"]{color:var(--app-danger)}
.workspace .status[data-state="paused"]{color:var(--app-warning)}
.workspace .yandex-search-group{border:0;box-shadow:none;background:transparent;padding:0;margin:18px 0}
.workspace .yandex-search-group h4{font-size:1rem;color:var(--app-muted);margin:0 0 8px}
.workspace .yandex-search-card{background:var(--app-field);padding:12px;gap:12px;margin:8px 0}
.workspace .yandex-search-card strong{font-size:1.02rem;line-height:1.35}
.workspace .yandex-search-card .muted{font-size:.875rem;line-height:1.45}
.workspace .yandex-search-card button{margin:0}
.workspace .yandex-search-actions a{font-size:.875rem;padding:6px 4px;line-height:1.4}
.workspace #yandexpreview{background:var(--app-field)}
.workspace #yandexpreview ol{padding-inline-start:24px}
.workspace #yandexpreview li{padding:4px 0}
body:not(:has(.workspace))>section{background:var(--app-panel);border-color:var(--app-line)}
body:not(:has(.workspace)) button{background:var(--app-raised);color:var(--app-text);border-color:var(--app-control-line)}
#ya-dialog button#ya-dialog-accept{background:var(--app-accent);color:var(--app-onaccent)}
#ya-dialog[data-danger="true"] button#ya-dialog-accept{background:#b91c1c;color:white}
@media(min-width:741px) and (hover:hover) and (pointer:fine){
 .workspace .settings-index button{font-size:.9rem}
 .workspace .userspage button,.workspace .userspage input{min-height:38px}
 .workspace #jobsummary .stat{min-height:56px;padding:8px 10px}
 .workspace .yandex-search-cover{width:72px;height:108px;flex-basis:72px}
}
@media(max-width:740px){
 body:has(.workspace){padding:0 12px;margin:0 auto}
 .workspace .layout{display:block}
 .workspace{font-size:15px}
 .workspace .toolbar h2{font-size:23px}
 .workspace h3{font-size:1.125rem}
 .workspace nav button,.workspace nav a,.workspace .sectiontabs button{font-size:.9rem;min-height:44px}
 .workspace .inputrow input{flex-basis:100%}
 .workspace .inputrow button{flex:1 1 130px;width:auto;min-height:44px}
 .workspace .submitrow button{width:100%;min-height:44px}
 .workspace .accountmenu>summary{min-height:44px}
 .workspace .yandex-search-card{padding:10px;gap:10px}
 .workspace .yandex-search-actions a{min-height:44px;display:inline-flex;align-items:center;box-sizing:border-box}
}
@media(max-width:480px){
 .workspace .yandex-search-card{grid-template-columns:56px minmax(0,1fr)}
 .workspace .yandex-search-cover{width:56px;height:84px}
}
/* Account disclosure: explicit icon geometry, aligned label and caret. */
.workspace .accountmenu{flex:0 1 auto;min-width:0;max-width:min(48%,280px)}
.workspace .accountmenu>summary{
 display:flex;align-items:center;gap:10px;list-style:none;min-height:44px;
 padding:5px 10px 5px 6px;border:1px solid var(--app-control-line);
 border-radius:11px;background:var(--app-raised);color:var(--app-text);
 font-size:.9375rem;font-weight:600;line-height:1.3;cursor:pointer
}
.workspace .accountmenu>summary::marker{content:""}
.workspace .accountmenu>summary:hover,.workspace .accountmenu[open]>summary{
 border-color:var(--app-accent);background:var(--app-panel)
}
.workspace .accountavatar{
 flex:0 0 30px;width:30px;height:30px;display:grid;place-items:center;
 border-radius:8px;color:var(--app-onaccent);background:var(--app-accent)
}
.workspace .accountavatar svg{width:19px;height:19px;display:block}
.workspace #accountname{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.workspace .accountchevron{display:block;width:17px;height:17px;flex:0 0 17px;color:var(--app-muted);transition:transform .15s ease}
.workspace .accountmenu[open] .accountchevron{transform:rotate(180deg)}
.workspace .accountpopup{
 width:210px;min-width:0;max-width:calc(100vw - 24px);box-sizing:border-box;
 padding:5px;gap:2px;top:calc(100% + 8px);border-color:var(--app-control-line);
 box-shadow:0 12px 30px #0004
}
.workspace .accountpopup a,.workspace .accountpopup button{
 display:flex;align-items:center;gap:10px;width:100%;min-height:42px;padding:8px 10px;
 line-height:1.35;font-size:.9375rem;text-align:left;border:0;border-radius:7px;
 color:var(--app-text);background:transparent
}
.workspace .accountpopup svg{display:block;width:19px;height:19px;flex:0 0 19px}
.workspace .accountpopup #logout{color:var(--app-danger);border-top:1px solid var(--app-line);border-radius:0 0 7px 7px}
.workspace .accountpopup a:hover,.workspace .accountpopup #logout:hover{background:var(--app-raised)}
@media(max-width:740px),(pointer:coarse){
 .workspace .accountmenu>summary,.workspace .accountpopup a,.workspace .accountpopup button{min-height:44px}
}
@media(max-width:360px){
 .workspace .accountmenu>summary{gap:6px;padding-right:7px}
 .workspace .accountavatar{width:28px;height:28px;flex-basis:28px}
 .workspace .accountchevron{width:15px;height:15px;flex-basis:15px}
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
