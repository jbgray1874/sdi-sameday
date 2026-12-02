// Optional browser rehearsal: NODE_PATH must include Playwright. No provider, device or credentials required.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const app = path.resolve(__dirname, "../../SDI_Automation/brief_lite");

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined,
    args: ["--autoplay-policy=no-user-gesture-required", "--mute-audio"]
  });
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.route("**/*", async route => {
      const url = new URL(route.request().url());
      if (url.hostname !== "sdi.test") return route.abort();
      if (url.pathname === "/") return route.fulfill({contentType:"text/html", path:path.join(app,"lite_page.html")});
      if (url.pathname.startsWith("/api/avatar/")) {
        const key = url.pathname.split("/").pop();
        return route.fulfill({contentType:"image/png", headers:{"X-SDI-Portrait-Rig":key+"-v1"},
          path:path.join(app,"brand/studio_portraits",key+".png")});
      }
      return route.fulfill({contentType:"application/json",body:["/api/projects","/api/spaces","/api/sessions"].includes(url.pathname)?"[]":"{}"});
    });
    await page.goto("http://sdi.test/");
    await page.evaluate(async () => {
      const ctx = new AudioContext();
      await ctx.resume();
      function signal() {
        const osc=ctx.createOscillator(), gain=ctx.createGain(), dest=ctx.createMediaStreamDestination();
        osc.connect(gain).connect(dest); gain.gain.value=0; osc.start();
        return {gain,stream:dest.stream};
      }
      window.portraitTest={out:signal(),input:signal(),audio:new Audio()};
      const h=portraitTest;
      h.audio.srcObject=h.out.stream;
      await h.audio.play();
      rt={audio:h.audio,mic:h.input.stream,comm:new Set()};
      watchOut(h.out.stream,h.audio,()=>rt&&rt.audio===h.audio);
      meter(h.input.stream);
    });
    for (const key of ["sid","beth","ray","isla"]) {
      await page.evaluate(async key => {
        await voFace({...CHARS[key],key});
        talkUI(true,"Speaking");
        portraitTest.out.gain.gain.value=0.14;
      },key);
      await page.waitForFunction(()=>!document.querySelector("#vo-mouth").hidden);
      assert.equal(await page.locator("#vo-orb").getAttribute("data-character-motion"),key);
      assert.equal(await page.locator("#vo-face").getAttribute("alt"),key[0].toUpperCase()+key.slice(1));
      assert(await page.evaluate(()=>faceMotion.step>=1&&faceMotion.frames.frames.length===7));
      await page.evaluate(()=>{portraitTest.audio.muted=true});
      await page.waitForFunction(()=>faceMotion.step===0);
      await page.evaluate(async()=>{
        portraitTest.audio.muted=false;
        await rtEvent({type:"input_audio_buffer.speech_started"});
        portraitTest.input.gain.gain.value=.12;
      });
      await page.waitForFunction(()=>document.querySelector("#vo-orb").hasAttribute("data-attending"));
      assert(await page.evaluate(()=>faceMotion.step===0));
      await page.evaluate(()=>{rt.paused=true;talkUI(true,"Paused")});
      assert(await page.evaluate(()=>faceMotion.step===0&&!document.querySelector("#vo-orb").hasAttribute("data-attending")));
      await page.evaluate(async()=>{
        rt.paused=false;portraitTest.input.gain.gain.value=0;
        await rtEvent({type:"input_audio_buffer.speech_stopped"});
        talkUI(true,"Speaking");
      });
      await page.waitForFunction(()=>faceMotion.step>0);
      await page.emulateMedia({reducedMotion:"reduce"});
      await page.waitForFunction(()=>faceMotion.step===0);
      await page.waitForTimeout(160);
      assert(await page.locator("#vo-mouth").isHidden());
      await page.emulateMedia({reducedMotion:"no-preference"});
      await page.evaluate(()=>{portraitTest.out.gain.gain.value=0;talkUI(false)});
      assert(await page.evaluate(()=>faceMotion.step===0));
    }
    await page.evaluate(async()=>{
      const old=rt;
      rt={audio:new Audio(),comm:new Set()};
      portraitTest.out.gain.gain.value=.2;
      await voFace({...CHARS.ray,key:"ray"});
      talkUI(true,"Speaking");
      old.mic.getTracks().forEach(t=>t.stop());
    });
    await page.waitForTimeout(200);
    assert(await page.evaluate(()=>faceMotion.step===0));
    assert.deepEqual(errors,[]);
    console.log("All four characters: playback, mute, interruption, caller attention, pause, reduced motion and reconnect passed.");
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
