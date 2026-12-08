// Optional real-browser smoke. Local assets and fake Telegram only, no bot token.
// CHROME_BIN=/path/to/chrome node tests/browser/focus-smoke.mjs
import {execFile} from "node:child_process";
import {createServer} from "node:http";
import {mkdtemp, readFile, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {promisify} from "node:util";

const assets = new URL("../../src/focus_ui/", import.meta.url);
const tags = {
  "board.css":"text/css", "board.js":"application/javascript",
  "telegram.js":"application/javascript", "checks.js":"application/javascript"
};
const pixel = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=";
const stub = 'window.Telegram={WebApp:{initData:location.search?"admin":"fixture",ready(){}}};';
const checks = `(async () => {
  const el=id=>document.getElementById(id);
  const wait=async(f)=>{for(let i=0;i<100;i++){if(f())return;await new Promise(r=>setTimeout(r,25));}throw Error("timeout");};
  try{
    await wait(()=>el("board").children.length===9);
    if(document.documentElement.scrollWidth>innerWidth)throw Error("horizontal overflow");
    if(location.search){
      el("board").children[0].click(); el("preview").click();
      if(el("board").querySelectorAll("img").length!==1)throw Error("preview not masked");
      el("save").click(); await wait(()=>el("notice").textContent==="Salvato.");
      document.documentElement.dataset.qa="passed"; return;
    }
    if(el("board").querySelectorAll("img").length!==1)throw Error("hidden tiles visible");
    el("board").children[1].click();
    await wait(()=>el("board").querySelectorAll("img").length===2 && !el("guess").querySelector("button").disabled);
    el("answer").value="MGS2"; el("guess").requestSubmit();
    await wait(()=>el("guess").hidden && el("notice").textContent==="Indovinato!");
    document.documentElement.dataset.qa="passed";
  }catch(e){document.documentElement.dataset.qa="failed: "+e.message;}
})();`;
let stage=0, adminStage=0;
const server=createServer(async(req,res)=>{
  const path=req.url.split("?")[0].slice(1);
  if(path==="api"){
    let input=""; for await(const chunk of req)input+=chunk;
    const b=JSON.parse(input);
    if(req.headers["x-telegram-init-data"]==="admin"){
      if(!(adminStage===0 && b.action==="view") && !(adminStage===1 && b.action==="save" && b.cell===0 && b.previous===null)){
        res.writeHead(400);res.end();return;
      }
      adminStage++;res.setHeader("Content-Type","application/json");
      res.end(JSON.stringify({setup:true,title:"Test",cell:adminStage===1?null:0,
        tiles:Array(9).fill(pixel),notice:adminStage===1?"":"Salvato."}));return;
    }
    if(req.headers["x-telegram-init-data"]!=="fixture" ||
       !((stage===0 && b.action==="view")||(stage===1 && b.action==="open" && b.cell===1 && b.revision==="1")||
       (stage===2 && b.action==="answer" && b.answer==="MGS2" && b.revision==="2"))){
      res.writeHead(400);res.end();return;
    }
    stage++;res.setHeader("Content-Type","application/json");
    res.end(JSON.stringify({title:"Test",left:3,solved:stage===3,revision:String(stage),reveals:stage===1?2:1,
      notice:stage===3?"Indovinato!":"",choices:stage===1?[1,3,5,7]:[],tiles:stage===1?{4:pixel}:{1:pixel,4:pixel}}));return;
  }
  if(!path){
    res.setHeader("Content-Type","text/html; charset=utf-8");
    const html=await readFile(new URL("index.html",assets),"utf8");
    res.end(html.replace(/https:\/\/telegram\.org\/js\/telegram-web-app\.js\?\d+/,"telegram.js").replace("</body>",'<script defer src="checks.js"></script></body>'));return;
  }
  if(!Object.hasOwn(tags,path)){res.writeHead(404);res.end();return;}
  res.setHeader("Content-Type",tags[path]);
  res.end(path==="telegram.js"?stub:path==="checks.js"?checks:await readFile(new URL(path,assets)));
});
const profile=await mkdtemp(join(tmpdir(),"fuoricampo-qa-"));
try {
  await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
  for (const suffix of ["","?admin"]) {
    const {stdout}=await promisify(execFile)(process.env.CHROME_BIN||"google-chrome",[
    "--headless","--disable-gpu","--disable-background-networking","--disable-component-update",
    "--no-first-run","--no-default-browser-check","--window-size=390,844",
    "--user-data-dir="+profile,"--virtual-time-budget=7000","--dump-dom",
    "http://127.0.0.1:"+server.address().port+"/"+suffix],{timeout:30000,maxBuffer:2**20});
    if(!stdout.includes('data-qa="passed"'))throw Error("Browser did not finish: "+(stdout.match(/data-qa="[^"]*"/)?.[0]||"no result"));
  }
  if(stage!==3 || adminStage!==2)throw Error("Incomplete pilot flow");
  console.log("Fuori campo: player solved the round, admin previewed and saved a crop.");
} finally {
  server.close();server.closeAllConnections();
  await rm(profile,{recursive:true,force:true,maxRetries:5,retryDelay:200});
}
