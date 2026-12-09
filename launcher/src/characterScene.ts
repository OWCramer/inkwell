// The 3D side of the character preview: a small three.js scene showing the character model
// (and the gear models made to fit it) converted from the player's own dump. Loaded lazily by
// CharacterPreview so three.js only downloads when there's a model to show.
import {
  AmbientLight, Box3, Color, DirectionalLight, Group, HemisphereLight, type Material, type Mesh,
  type MeshStandardMaterial, type Object3D, PerspectiveCamera, Scene, Vector3, WebGLRenderer,
} from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";

export interface CharacterLook {
  /** The character model, then any gear posed to fit it. */
  urls: string[];
  /** "#rrggbb" or null to keep the model's own colours. */
  skin: string | null;
  eyes: string | null;
}

/** Materials the converter names so the look can be recoloured without reconverting. */
const SKIN_MATERIALS = new Set(["Skin", "SkinEyelid"]);
const EYE_MATERIALS = new Set(["EyeIris"]);

export class CharacterScene {
  private renderer: WebGLRenderer;
  private scene = new Scene();
  private camera = new PerspectiveCamera(28, 1, 0.5, 400);
  private controls: OrbitControls;
  private loader = new GLTFLoader();
  private loaded = new Map<string, Promise<Group>>();
  private shown = new Group();
  private resize: ResizeObserver;
  private look: CharacterLook = { urls: [], skin: null, eyes: null };
  private generation = 0;
  private framed = false;
  /** Called with true while models load, and with an error message if the character fails. */
  onState: (loading: boolean, error: string | null) => void = () => {};

  constructor(private host: HTMLElement) {
    this.renderer = new WebGLRenderer({ antialias: true, alpha: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    this.renderer.domElement.style.display = "block";
    this.renderer.domElement.style.touchAction = "none";
    host.appendChild(this.renderer.domElement);

    this.scene.add(new HemisphereLight(0xffffff, 0x50485a, 1.6));
    this.scene.add(new AmbientLight(0xffffff, 0.4));
    const key = new DirectionalLight(0xffffff, 2.2);
    key.position.set(6, 14, 12);
    this.scene.add(key);
    const rim = new DirectionalLight(0xb9a6ff, 1.0);
    rim.position.set(-8, 6, -10);
    this.scene.add(rim);
    this.scene.add(this.shown);

    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enablePan = false;
    this.controls.minPolarAngle = Math.PI * 0.3;
    this.controls.maxPolarAngle = Math.PI * 0.62;
    this.controls.addEventListener("change", () => this.render());

    this.resize = new ResizeObserver(() => this.fit());
    this.resize.observe(host);
    this.fit();
  }

  /** Show this look. Models already loaded are reused; colours apply immediately. */
  async set(look: CharacterLook) {
    const sameModels = look.urls.join("|") === this.look.urls.join("|");
    this.look = look;
    if (sameModels && this.shown.children.length) {
      this.recolor();
      return;
    }
    const generation = ++this.generation;
    this.onState(true, null);
    const results = await Promise.allSettled(look.urls.map((u) => this.load(u)));
    if (generation !== this.generation) return;
    const [character] = results;
    if (!character || character.status === "rejected") {
      this.onState(false, character?.status === "rejected" ? String(character.reason?.message ?? character.reason) : "no model");
      return;
    }
    this.shown.clear();
    for (const r of results) if (r.status === "fulfilled") this.shown.add(r.value);
    this.recolor();
    if (!this.framed) this.frame(character.value);
    this.onState(false, null);
    this.render();
  }

  dispose() {
    this.generation++;
    this.resize.disconnect();
    this.controls.dispose();
    for (const p of this.loaded.values()) void p.then(disposeTree, () => {});
    this.renderer.dispose();
    this.renderer.domElement.remove();
  }

  private load(url: string): Promise<Group> {
    let p = this.loaded.get(url);
    if (!p) {
      p = this.loader.loadAsync(url).then((gltf) => gltf.scene);
      p.catch(() => this.loaded.delete(url));
      this.loaded.set(url, p);
    }
    return p;
  }

  private recolor() {
    const { skin, eyes } = this.look;
    this.shown.traverse((o) => {
      for (const m of materials(o)) {
        const std = m as MeshStandardMaterial;
        if (!std.color) continue;
        // Remember the converter's own colour so "unknown" can go back to it.
        const original = (std.userData.inkwellColor ??= std.color.clone()) as Color;
        if (SKIN_MATERIALS.has(m.name)) std.color.set(skin ?? original);
        else if (EYE_MATERIALS.has(m.name)) std.color.set(eyes ?? original);
      }
    });
    this.render();
  }

  /** Aim the camera at the whole character, from the front. */
  private frame(object: Object3D) {
    const box = new Box3().setFromObject(object);
    const size = box.getSize(new Vector3());
    const center = box.getCenter(new Vector3());
    const fov = (this.camera.fov * Math.PI) / 180;
    const distance = (size.y * 0.56) / Math.tan(fov / 2);
    this.controls.target.copy(center);
    this.camera.position.set(center.x + distance * 0.26, center.y + size.y * 0.06, center.z + distance);
    this.controls.minDistance = distance * 0.45;
    this.controls.maxDistance = distance * 1.4;
    this.controls.update();
    this.framed = true;
  }

  private fit() {
    const { clientWidth: w, clientHeight: h } = this.host;
    if (!w || !h) return;
    this.renderer.setSize(w, h, false);
    this.renderer.domElement.style.width = `${w}px`;
    this.renderer.domElement.style.height = `${h}px`;
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.render();
  }

  private render() {
    this.renderer.render(this.scene, this.camera);
  }
}

function materials(o: Object3D): Material[] {
  const m = (o as Mesh).material;
  return !m ? [] : Array.isArray(m) ? m : [m];
}

function disposeTree(root: Object3D) {
  root.traverse((o) => {
    const mesh = o as Mesh;
    mesh.geometry?.dispose();
    for (const m of materials(o)) {
      for (const v of Object.values(m)) if (v && typeof v === "object" && "isTexture" in v) (v as { dispose(): void }).dispose();
      m.dispose();
    }
  });
}
