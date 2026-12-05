(function(){const sel=document.getElementById("switch_id"),btn=document.getElementById("btn-ports");
if(!sel||!btn)return;function maj(){btn.setAttribute("hx-post","/admin/equipements/"+sel.value+"/ports");if(window.htmx)htmx.process(btn);}
sel.addEventListener("change",maj);document.addEventListener("DOMContentLoaded",maj);maj();})();
