import * as THREE from 'three';
import { sampleGroundHeight, clampToArena, ARENA_RADIUS } from './level.js';

const PATROL_SPEED = 2.2;
const CHASE_SPEED = 4.6;
const CHASE_RANGE = 45;
const ATTACK_RANGE = 26;
const SHOT_INTERVAL = 1.6;
const HIT_CHANCE = 0.35;
const ENEMY_HEALTH = 30;

// Shared geometry/materials for all humanoid enemies.
function makeHumanoid() {
  const skinMat = new THREE.MeshLambertMaterial({ color: 0x8a6f4d });
  const uniformMat = new THREE.MeshLambertMaterial({ color: 0x3b4a2a });
  const darkMat = new THREE.MeshLambertMaterial({ color: 0x22281c });

  const group = new THREE.Group();

  const torso = new THREE.Mesh(new THREE.BoxGeometry(0.7, 0.9, 0.4), uniformMat);
  torso.position.y = 1.25;

  const head = new THREE.Mesh(new THREE.BoxGeometry(0.4, 0.4, 0.4), skinMat);
  head.position.y = 1.95;

  const helmet = new THREE.Mesh(new THREE.BoxGeometry(0.5, 0.2, 0.5), darkMat);
  helmet.position.y = 2.2;

  const armGeo = new THREE.BoxGeometry(0.2, 0.8, 0.2);
  const armL = new THREE.Mesh(armGeo, uniformMat);
  armL.position.set(-0.47, 1.3, 0);
  const armR = new THREE.Mesh(armGeo, uniformMat);
  armR.position.set(0.47, 1.3, 0);

  const legGeo = new THREE.BoxGeometry(0.25, 0.85, 0.25);
  const legL = new THREE.Mesh(legGeo, darkMat);
  legL.position.set(-0.2, 0.42, 0);
  const legR = new THREE.Mesh(legGeo, darkMat);
  legR.position.set(0.2, 0.42, 0);

  // Rifle held in right hand.
  const rifle = new THREE.Mesh(new THREE.BoxGeometry(0.1, 0.1, 0.8), darkMat);
  rifle.position.set(0.47, 1.35, -0.35);

  group.add(torso, head, helmet, armL, armR, legL, legR, rifle);
  return { group, armL, armR, legL, legR };
}

class Enemy {
  constructor(manager, x, z) {
    this.manager = manager;
    const parts = makeHumanoid();
    this.group = parts.group;
    this.armL = parts.armL;
    this.armR = parts.armR;
    this.legL = parts.legL;
    this.legR = parts.legR;

    this.group.position.set(x, sampleGroundHeight(x, z), z);
    this.group.userData.enemy = this;

    this.health = ENEMY_HEALTH;
    this.state = 'patrol'; // patrol | chase | attack | dead
    this.phase = Math.random() * Math.PI * 2;
    this.shotTimer = SHOT_INTERVAL * (0.5 + Math.random());
    this.patrolTarget = this._randomPatrolPoint();
    this.deathTimer = 0;
  }

  _randomPatrolPoint() {
    const ang = Math.random() * Math.PI * 2;
    const dist = 10 + Math.random() * (ARENA_RADIUS - 15);
    return new THREE.Vector3(Math.cos(ang) * dist, 0, Math.sin(ang) * dist);
  }

  damage(amount) {
    if (this.state === 'dead') return false;
    this.health -= amount;
    if (this.health <= 0) {
      this.state = 'dead';
      this.deathTimer = 1.2;
      return true; // killed
    }
    return false;
  }

  update(dt, playerPos, colliders) {
    if (this.state === 'dead') {
      // Ragdoll-lite: tip over and sink away.
      this.deathTimer -= dt;
      this.group.rotation.x = Math.min(Math.PI / 2, this.group.rotation.x + dt * 4);
      if (this.deathTimer < 0.4) {
        const k = this.deathTimer / 0.4;
        this.group.traverse((o) => {
          if (o.material) {
            o.material.transparent = true;
            o.material.opacity = Math.max(0, k);
          }
        });
      }
      return this.deathTimer > 0;
    }

    const pos = this.group.position;
    const toPlayer = new THREE.Vector3().subVectors(playerPos, pos);
    toPlayer.y = 0;
    const dist = toPlayer.length();

    if (dist < ATTACK_RANGE) this.state = 'attack';
    else if (dist < CHASE_RANGE) this.state = 'chase';
    else this.state = 'patrol';

    let target;
    let speed;
    if (this.state === 'patrol') {
      target = this.patrolTarget;
      speed = PATROL_SPEED;
      if (pos.distanceTo(this.patrolTarget) < 2) {
        this.patrolTarget = this._randomPatrolPoint();
      }
    } else {
      target = playerPos;
      speed = CHASE_SPEED;
    }

    const dir = new THREE.Vector3().subVectors(target, pos);
    dir.y = 0;
    if (dir.lengthSq() > 0.01) {
      dir.normalize();
      pos.x += dir.x * speed * dt;
      pos.z += dir.z * speed * dt;
      clampToArena(pos, colliders, 0.5);
      pos.y = sampleGroundHeight(pos.x, pos.z);
      this.group.rotation.y = Math.atan2(dir.x, dir.z) + Math.PI;
    }

    // Walk-cycle animation.
    this.phase += dt * speed * 3;
    const swing = Math.sin(this.phase) * 0.6;
    this.legL.rotation.x = swing;
    this.legR.rotation.x = -swing;
    if (this.state === 'attack') {
      // Aim arms toward the player.
      this.armL.rotation.x = -Math.PI / 2;
      this.armR.rotation.x = -Math.PI / 2;
    } else {
      this.armL.rotation.x = -swing;
      this.armR.rotation.x = swing;
    }

    // Shoot back.
    if (this.state !== 'patrol' && dist < ATTACK_RANGE) {
      this.shotTimer -= dt;
      if (this.shotTimer <= 0) {
        this.shotTimer = SHOT_INTERVAL * (0.7 + Math.random() * 0.6);
        this.manager.enemyShoot(this, dist);
      }
    }

    return true; // alive
  }

  dispose(scene) {
    scene.remove(this.group);
    this.group.traverse((o) => {
      if (o.geometry) o.geometry.dispose();
    });
  }
}
export class EnemyManager {
  constructor(scene, colliders) {
    this.scene = scene;
    this.colliders = colliders;
    this.enemies = [];
    this.wave = 0;
    this.spawnQueue = 0;
    this.spawnTimer = 0;
    this.betweenWaves = 2.5;

    // Callbacks wired by main.js
    this.onEnemyKilled = null; // (enemy) => {}
    this.onPlayerHit = null; // (amount) => {}
    this.onWaveStart = null; // (wave) => {}
  }

  reset() {
    for (const e of this.enemies) e.dispose(this.scene);
    this.enemies = [];
    this.wave = 0;
    this.spawnQueue = 0;
    this.betweenWaves = 2.5;
  }

  get aliveCount() {
    return this.enemies.filter((e) => e.state !== 'dead').length;
  }

  get meshes() {
    return this.enemies.map((e) => e.group);
  }

  _spawnEnemy(playerPos) {
    // Spawn on a ring away from the player.
    let x, z;
    for (let tries = 0; tries < 10; tries++) {
      const ang = Math.random() * Math.PI * 2;
      const dist = 35 + Math.random() * 25;
      x = playerPos.x + Math.cos(ang) * dist;
      z = playerPos.z + Math.sin(ang) * dist;
      if (Math.hypot(x, z) < ARENA_RADIUS - 4) break;
    }
    const enemy = new Enemy(this, x, z);
    this.enemies.push(enemy);
    this.scene.add(enemy.group);
  }

  enemyShoot(enemy, dist) {
    // Probability-based hit that falls off with distance.
    const chance = HIT_CHANCE * Math.max(0.25, 1 - dist / (ATTACK_RANGE * 1.5));
    if (Math.random() < chance) {
      const dmg = 6 + Math.floor(Math.random() * 8);
      if (this.onPlayerHit) this.onPlayerHit(dmg);
    }
  }

  update(dt, playerPos) {
    // Wave management.
    if (this.spawnQueue === 0 && this.aliveCount === 0) {
      this.betweenWaves -= dt;
      if (this.betweenWaves <= 0) {
        this.wave++;
        this.spawnQueue = 3 + this.wave * 2;
        this.spawnTimer = 0;
        if (this.onWaveStart) this.onWaveStart(this.wave);
      }
    }

    // Stagger spawns.
    if (this.spawnQueue > 0) {
      this.spawnTimer -= dt;
      if (this.spawnTimer <= 0) {
        this._spawnEnemy(playerPos);
        this.spawnQueue--;
        this.spawnTimer = 0.8;
      }
    }

    // Update enemies, removing finished deaths.
    for (let i = this.enemies.length - 1; i >= 0; i--) {
      const e = this.enemies[i];
      const alive = e.update(dt, playerPos, this.colliders);
      if (!alive) {
        e.dispose(this.scene);
        this.enemies.splice(i, 1);
      }
    }

    // Reset the between-wave timer once a wave is fully spawned.
    if (this.spawnQueue === 0 && this.aliveCount > 0) {
      this.betweenWaves = 2.5;
    }
  }
}

