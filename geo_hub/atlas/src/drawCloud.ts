import {
  BufferGeometry,
  BufferAttribute,
  PerspectiveCamera,
  Points,
  PointsMaterial,
  Scene,
  WebGLRenderer,
} from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";

// The mapper emits metres in a sensor-local XY plane. Center the view only.
export function drawCloud(root: HTMLElement, xyz: Float32Array) {
  const renderer = new WebGLRenderer({ antialias: true });
  const scene = new Scene();
  const camera = new PerspectiveCamera(45, 1, 0.01, 100);
  const geometry = new BufferGeometry();
  geometry.setAttribute("position", new BufferAttribute(xyz, 3));
  geometry.computeBoundingBox();
  geometry.computeBoundingSphere();
  const bounds = geometry.boundingBox!;
  const { center, radius } = geometry.boundingSphere!;
  const span = Math.max(0.1, radius);
  const material = new PointsMaterial({
    color: 0xbdf794,
    size: 3,
    sizeAttenuation: false,
  });
  const points = new Points(geometry, material);
  scene.add(points);
  renderer.setClearColor(0x102f2e);
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  root.appendChild(renderer.domElement);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.target.copy(center);
  controls.maxDistance = span * 20;
  controls.minDistance = span * 0.02;
  const render = () => renderer.render(scene, camera);
  function fit() {
    const w = Math.max(root.clientWidth, 1),
      h = Math.max(root.clientHeight, 1);
    renderer.setSize(w, h);
    camera.aspect = w / h;
    camera.near = span * 0.001;
    camera.far = span * 50;
    camera.updateProjectionMatrix();
    camera.position.copy(center);
    camera.position.z += (span * 3) / Math.min(camera.aspect, 1);
    controls.update();
    render();
  }
  controls.addEventListener("change", render);
  const observer = new ResizeObserver(fit);
  observer.observe(root);
  fit();
  const dz = bounds.max.z - bounds.min.z;
  return {
    summary:
      (xyz.length / 3).toLocaleString() +
      " points · XY extent " +
      (bounds.max.x - bounds.min.x).toFixed(2) +
      " × " +
      (bounds.max.y - bounds.min.y).toFixed(2) +
      " m · " +
      (dz === 0 ? "Planar scan" : "Z range " + dz.toFixed(2) + " m"),
    dispose() {
      observer.disconnect();
      controls.removeEventListener("change", render);
      controls.dispose();
      geometry.dispose();
      material.dispose();
      renderer.dispose();
      renderer.domElement.remove();
    },
  };
}
