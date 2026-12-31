# Jungle Fire — Vietnam FPS Prototype

A playable Vietnam War–themed first-person shooter prototype built with
[Three.js](https://threejs.org) (loaded from CDN) and plain HTML/CSS/JS.
Survive wave after wave of jungle soldiers in a foggy, tree-filled arena.

## Run it

ES modules require HTTP, so open the game through a static server (any one works):

```bash
# Option 1: bundled zero-dependency server (from the repo root)
npm run game            # serves http://localhost:8080

# Option 2: Python
python -m http.server 8080 -d game

# Option 3: Node npx
npx serve game
```

Then open **http://localhost:8080** in a modern browser (Chrome/Edge/Firefox).
An internet connection is required on first load for the Three.js CDN import.

## Controls

| Input          | Action                  |
| -------------- | ----------------------- |
| Click          | Lock mouse / start      |
| W A S D        | Move                    |
| Shift          | Sprint                  |
| Mouse          | Look                    |
| Left click     | Fire (hold for auto)    |
| R              | Reload                  |

## Gameplay

- Hitscan M4A1 rifle: 30-round magazine, 120 reserve rounds, reload timer.
- Enemies spawn in waves around the player, patrol, chase, and shoot back.
- Each kill scores 100 points; new waves get bigger.
- Health regenerates nowhere — take cover behind huts and trees.
- Die and you get a K.I.A. screen with your final score and a Restart button.

## Project layout

```
game/
  index.html        Entry page, import map, HUD + overlay markup
  styles.css        HUD styling, crosshair, screens
  js/
    main.js         Renderer, game loop, state wiring
    player.js       Pointer-lock look, WASD/sprint, hitscan rifle, ammo/reload
    enemies.js      Humanoid enemies, wave spawning, patrol/chase/attack FSM
    level.js        Terrain, fog, trees, foliage, huts, collision helpers
    hud.js          DOM HUD updates (health, ammo, score, screens)
scripts/serve-game.mjs  Static server for local play
```
