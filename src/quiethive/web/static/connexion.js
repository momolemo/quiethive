(function(){const s=document.getElementById("tenant");const a=document.getElementById("voir-oidc");
function go(){if(s&&s.value&&s.value!=="__plateforme__"){location.href="/connexion?t="+encodeURIComponent(s.value);}}
if(a)a.addEventListener("click",e=>{e.preventDefault();go();});
if(s)s.addEventListener("change",()=>{const p=new URLSearchParams(location.search);if(s.value&&s.value!=="__plateforme__"&&p.get("t")!==s.value)go();});})();
