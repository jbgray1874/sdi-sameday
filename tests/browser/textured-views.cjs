/* Run with Node + Playwright, MODEL_VIEWER_JS pointing to the production 3.5.0
   bundle and TEXTURED_GLB to a local asymmetric textured GLB (tested with Khronos Duck). */
const { chromium, devices } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const { createHash } = require("node:crypto");
const html = path.resolve(__dirname, "../../SDI_Automation/brief_lite/lite_page.html");
const angles = { Front: 0, Side: -Math.PI/2, Rear: -Math.PI, Perspective: 0.6 };

async function exercise(browser, phone) {
  const context = await browser.newContext(phone ? { ...devices["Pixel 7"], reducedMotion:"reduce" } :
    {viewport:{width:1440, height:960}, reducedMotion:"no-preference"});
  try {
    const page = await context.newPage();
    let release;
    const gate = new Promise(resolve=>{release=resolve});
    await page.route("**/*", async r=>{
      const u=new URL(r.request().url());
      if(u.pathname.endsWith("/model-viewer.min.js"))
        return r.fulfill({path:process.env.MODEL_VIEWER_JS,contentType:"text/javascript",headers:{"Access-Control-Allow-Origin":"*"}});
      if(u.host!=="sdi.test")return r.abort();
      if(u.pathname==="/")return r.fulfill({path:html,contentType:"text/html"});
      if(u.pathname.startsWith("/api/real3d/"))
        return r.fulfill({json:{status:"done",url:"/"+u.searchParams.get("label")+".glb"}});
      if(u.pathname==="/A.glb"||u.pathname==="/C.glb"){
        if(u.pathname==="/A.glb")await gate;
        return r.fulfill({path:process.env.TEXTURED_GLB,contentType:"model/gltf-binary"});
      }
      if(u.pathname==="/B.glb")return r.fulfill({status:404});
      return r.fulfill({json:["/api/projects","/api/spaces","/api/sessions"].includes(u.pathname)?[]:{}});
    });
    await page.goto("http://sdi.test/");
    async function card(label){
      await page.evaluate(label=>{
        const mesh={size:[2,1,1],parts:[{x:0,y:0,z:0,w:1,h:2,d:1,colour:"#67839a"}]};
        const el=m3dCard(mesh,"Design review",label);el.dataset.testOption=label;
      },label);
      return page.locator('[data-test-option="'+label+'"]');
    }
    const a=await card("A");
    await a.locator("canvas").scrollIntoViewIfNeeded();
    const click=async (scope,label)=>{
      const btn=scope.getByRole("button",{name:label,exact:true});
      if(phone)await btn.tap();else await btn.click();
    };
    async function drag(x,y){
    if(phone){
      const cdp=await context.newCDPSession(page);
      for(const [type,dx] of [["touchStart",0],["touchMove",15],["touchMove",55],["touchMove",85],["touchEnd",0]])
        await cdp.send("Input.dispatchTouchEvent",{type,touchPoints:type==="touchEnd"?[]:[{x:x+dx,y}]});
      await cdp.detach();
    }else{
      await page.mouse.move(x,y);await page.mouse.down();await page.mouse.move(x+85,y,{steps:8});await page.mouse.up();
    }
    }
    const startButton=phone?"Rotate":"Pause rotation";
    await a.getByRole("button",{name:startButton,exact:true}).waitFor();
    await a.locator("model-viewer[inert]").waitFor({state:"attached"});
    await click(a,"Side");
    await click(a,"Move");
    const cv=a.locator("canvas[id]");
    const pixels=()=>cv.evaluate(c=>c.toDataURL());
    const side=await pixels();
    const rect=await cv.boundingBox();
    await drag(rect.x+rect.width/3,rect.y+rect.height/2);
    assert.notEqual(await pixels(),side,"Move should reposition the scale model");
    release();
    const mv=a.locator("model-viewer:not([inert])");
    await mv.waitFor({timeout:30000});
    await mv.scrollIntoViewIfNeeded();
    const orbit=async theta=>page.waitForFunction(({theta})=>{
      const mv=document.querySelector("[data-test-option=A] model-viewer:not([inert])");
      return mv?.loaded && Math.cos(mv.getCameraOrbit().theta-theta)>0.9999;
    },{theta});
    await orbit(angles.Side);
    assert.equal(await a.getByRole("button",{name:"Rotate",exact:true}).getAttribute("aria-pressed"),"false");
    assert.equal(await a.getByRole("button",{name:"Move",exact:true}).getAttribute("aria-pressed"),"true");
    const camera=()=>mv.evaluate(el=>{
      const {theta,phi,radius}=el.getCameraOrbit(),{x,y,z}=el.getCameraTarget();
      return {theta,phi,radius,x,y,z}
    });
    const before=await camera();
    const surface=await mv.boundingBox();
    await drag(surface.x+surface.width/3,surface.y+surface.height/2);
    const after=await camera();
    for(const key of ["theta","phi","radius"])assert(Math.abs(after[key]-before[key])<0.0001,key+" changed in Move");
    assert(Math.hypot(after.x-before.x,after.y-before.y,after.z-before.z)>0.001,"target moved");
    const frames=new Set();
    async function frame(){
      await mv.evaluate(el=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
      return createHash("sha256").update(await mv.screenshot()).digest("hex");
    }
    for(const [label,theta] of Object.entries(angles)){
      await click(a,label);await orbit(theta);
      assert.equal(await mv.evaluate(el=>el.turntableRotation),0);
      frames.add(await frame());
    }
    assert.equal(frames.size,4,"The four camera presets must render distinct views");
    await click(a,"Rotate");
    await page.waitForFunction(()=>document.querySelector("model-viewer").turntableRotation>0.04);
    await click(a,"Pause rotation");
    const stopped=await mv.evaluate(el=>el.turntableRotation);
    await page.waitForTimeout(250);
    assert.equal(await mv.evaluate(el=>el.turntableRotation),stopped);
    await click(a,"Rotate");await mv.scrollIntoViewIfNeeded();
    const box=await mv.boundingBox(), x=box.x+box.width*.45, y=box.y+box.height*.48;
    const oldTheta=await mv.evaluate(el=>el.getCameraOrbit().theta);
    await drag(x,y);
    await page.waitForFunction(theta=>{
      const mv=document.querySelector("model-viewer");
      return !mv.autoRotate && Math.abs(mv.getCameraOrbit().theta-theta)>0.08;
    },oldTheta);
    await click(a,"Perspective");await orbit(angles.Perspective);
    const b=await card("B");
    await b.getByText("Showing the scale model.",{exact:false}).waitFor();
    assert.equal(await b.locator("model-viewer").count(),0);
    await click(b,"Rear");
    await orbit(angles.Perspective);
    const c=await card("C");
    const second=c.locator("model-viewer:not([inert])");
    await second.waitFor();
    assert.equal(await second.evaluate(el=>el.autoRotate),!phone,"Respect the initial motion preference on handoff");
    await click(c,"Front");
    await orbit(angles.Perspective);
    console.log(phone?"Phone emulation passed":"Desktop passed");
  }finally{await context.close()}
}

(async()=>{
  assert(process.env.MODEL_VIEWER_JS && process.env.TEXTURED_GLB,"Set MODEL_VIEWER_JS and TEXTURED_GLB");
  const browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
    args:["--use-angle=swiftshader","--enable-unsafe-swiftshader"]});
  try{await exercise(browser,false);await exercise(browser,true)}finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
