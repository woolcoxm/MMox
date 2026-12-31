import * as THREE from 'three';

// Seeded RNG so the jungle layout is stable between runs.
function mulberry32(seed) {
  let a = seed >>> 0;
  return function () {
    a |= 0; a = (a + 0x6D2B79F5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export const ARENA_RADIUS = 90;

export function createLevel(scene) {
  const rand = mulberry32(1968);

  // --- Atmosphere ---
  scene.fog = new THREE.FogExp2(0x2c3a24, 0.022);
  scene.background = new THREE.Color(0x39472e);

  const hemi = new THREE.HemisphereLight(0xb8c9a0, 0x2a331d, 0.9);
  scene.add(hemi);

  const sun = new THREE.DirectionalLight(0xffe9b0, 1.1);
  sun.position.set(60, 90, 30);
  scene.add(sun);

  // --- Terrain ---
  const SIZE = ARENA_RADIUS * 2 + 40;
  const terrainGeo = new THREE.PlaneGeometry(SIZE, SIZE, 64, 64);
  terrainGeo.rotateX(-Math.PI / 2);
  const posAttr = terrainGeo.attributes.position;
  for (let i = 0; i < posAttr.count; i++) {
    const x = posAttr.getX(i);
    const z = posAttr.getZ(i);
    const d = Math.hypot(x, z);
    // Flat spawn area in the middle, gentle rolling hills further out.
    const flat = THREE.MathUtils.smoothstep(d, 8, 30);
    const h =
      (Math.sin(x * 0.06) * Math.cos(z * 0.05) * 1.6 +
        Math.sin(x * 0.15 + z * 0.11) * 0.5) * flat;
    posAttr.setY(i, h);
  }
  terrainGeo.computeVertexNormals();

  const terrain = new THREE.Mesh(
    terrainGeo,
    new THREE.MeshLambertMaterial({ color: 0x3d5226 })
  );
  scene.add(terrain);

  // --- Shared materials / geometries ---
  const trunkMat = new THREE.MeshLambertMaterial({ color: 0x4a3520 });
  const canopyMats = [0x2f4d1e, 0x3a5c26, 0x27411a].map(
    (c) => new THREE.MeshLambertMaterial({ color: c })
  );
  const trunkGeo = new THREE.CylinderGeometry(0.35, 0.55, 5, 6);
  const canopyGeo = new THREE.ConeGeometry(2.6, 6, 7);
  const foliageGeo = new THREE.IcosahedronGeometry(0.9, 0);
  const foliageMat = new THREE.MeshLambertMaterial({ color: 0x35591f });

  const colliders = []; // { x, z, r } circles for trees/huts

  function placeTree(x, z) {
    const y = sampleGroundHeight(x, z);
    const tree = new THREE.Group();
    const trunk = new THREE.Mesh(trunkGeo, trunkMat);
    trunk.position.y = 2.5;
    const canopy = new THREE.Mesh(
      canopyGeo,
      canopyMats[Math.floor(rand() * canopyMats.length)]
    );
    canopy.position.y = 6.5;
    const s = 0.8 + rand() * 0.7;
    tree.scale.setScalar(s);
    tree.add(trunk, canopy);
    tree.position.set(x, y, z);
    tree.rotation.y = rand() * Math.PI * 2;
    scene.add(tree);
    colliders.push({ x, z, r: 0.7 * s });
  }

  function placeFoliage(x, z) {
    const y = sampleGroundHeight(x, z);
    const bush = new THREE.Mesh(foliageGeo, foliageMat);
    bush.position.set(x, y + 0.4, z);
    bush.scale.set(1 + rand(), 0.7 + rand() * 0.6, 1 + rand());
    scene.add(bush);
  }

  // Trees: keep the central spawn area clear.
  for (let i = 0; i < 130; i++) {
    const ang = rand() * Math.PI * 2;
    const dist = 14 + rand() * (ARENA_RADIUS - 14);
    placeTree(Math.cos(ang) * dist, Math.sin(ang) * dist);
  }
  for (let i = 0; i < 160; i++) {
    const ang = rand() * Math.PI * 2;
    const dist = 6 + rand() * ARENA_RADIUS;
    placeFoliage(Math.cos(ang) * dist, Math.sin(ang) * dist);
  }

  // --- Huts ---
  const wallMat = new THREE.MeshLambertMaterial({ color: 0x6b5433 });
  const roofMat = new THREE.MeshLambertMaterial({ color: 0x3f3222 });
  const hutPositions = [
    [18, -14], [-22, 10], [8, 26], [-14, -28],
  ];
  for (const [hx, hz] of hutPositions) {
    const y = sampleGroundHeight(hx, hz);
    const hut = new THREE.Group();
    const walls = new THREE.Mesh(new THREE.BoxGeometry(5, 2.6, 4), wallMat);
    walls.position.y = 1.3;
    const roof = new THREE.Mesh(new THREE.ConeGeometry(4.2, 2.2, 4), roofMat);
    roof.position.y = 3.7;
    roof.rotation.y = Math.PI / 4;
    hut.add(walls, roof);
    hut.position.set(hx, y, hz);
    hut.rotation.y = rand() * Math.PI * 2;
    scene.add(hut);
    colliders.push({ x: hx, z: hz, r: 3.2 });
  }

  return { colliders };
}

export function sampleGroundHeight(x, z) {
  // Mirrors the terrain displacement in createLevel().
  const d = Math.hypot(x, z);
  const flat = THREE.MathUtils.smoothstep(d, 8, 30);
  return (
    (Math.sin(x * 0.06) * Math.cos(z * 0.05) * 1.6 +
      Math.sin(x * 0.15 + z * 0.11) * 0.5) * flat
  );
}

export function clampToArena(position, colliders, radius = 0.6) {
  // Keep inside the arena circle.
  const d = Math.hypot(position.x, position.z);
  if (d > ARENA_RADIUS) {
    const k = ARENA_RADIUS / d;
    position.x *= k;
    position.z *= k;
  }
  // Push out of tree/hut colliders.
  for (const c of colliders) {
    const dx = position.x - c.x;
    const dz = position.z - c.z;
    const dist = Math.hypot(dx, dz);
    const minDist = c.r + radius;
    if (dist < minDist && dist > 0.0001) {
      const push = (minDist - dist) / dist;
      position.x += dx * push;
      position.z += dz * push;
    }
  }
}
