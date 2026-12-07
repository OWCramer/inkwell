// A slice of the network catalog, for designing without a backend.
import type { Catalog } from "../generated";

export const SAMPLE_CATALOG: Catalog = {
  "gameVersion": 0,
  "weapons": [
    {
      "id": 1010,
      "key": "Shot_First00",
      "name": "Splattershot Jr.",
      "main": "Shot_First_00",
      "sub": "Splat Bomb",
      "special": "Bubbler"
    },
    {
      "id": 1040,
      "key": "Shot_Normal00",
      "name": "Splattershot",
      "main": "Shot_Normal_00",
      "sub": "Burst Bomb",
      "special": "Bomb Rush"
    },
    {
      "id": 2010,
      "key": "Roller_Normal00",
      "name": "Splat Roller",
      "main": "Roller_Normal_00",
      "sub": "Suction Bomb",
      "special": "Killer Wail"
    },
    {
      "id": 4010,
      "key": "Charge_Normal00",
      "name": "Splat Charger",
      "main": "Charge_Normal_00",
      "sub": "Splat Bomb",
      "special": "Bomb Rush"
    },
    {
      "id": 1060,
      "key": "Shot_QuickMiddle00",
      "name": "N-ZAP '85",
      "main": "Shot_QuickMiddle_00",
      "sub": "Splat Bomb",
      "special": "Echolocator"
    },
    {
      "id": 4000,
      "key": "Charge_Quick00",
      "name": "Classic Squiffer",
      "main": "Charge_Quick_00",
      "sub": "Point Sensor",
      "special": "Bubbler"
    },
    {
      "id": 1070,
      "key": "Shot_Expert00",
      "name": "Splattershot Pro",
      "main": "Shot_Expert_00",
      "sub": "Splat Bomb",
      "special": "Inkstrike"
    },
    {
      "id": 2020,
      "key": "Roller_Heavy00",
      "name": "Dynamo Roller",
      "main": "Roller_Heavy_00",
      "sub": "Sprinkler",
      "special": "Echolocator"
    },
    {
      "id": 3000,
      "key": "BigBall_Strong00",
      "name": "Bloblobber",
      "main": "Roller_SpecAdjust01",
      "sub": "Splash Wall",
      "special": "Inkstrike"
    },
    {
      "id": 5000,
      "key": "Gatling_Standard00",
      "name": "Gatling_Standard00(\u4eee)",
      "main": "Charge_Light_00",
      "sub": "Splat Bomb",
      "special": "Inkzooka"
    }
  ],
  "gear": {
    "head": [
      {
        "id": 1,
        "key": "First",
        "name": "White Headband",
        "brand": "SquidForce",
        "ability": "Ink Recovery Up",
        "rarity": 0
      },
      {
        "id": 1000,
        "key": "CAP000",
        "name": "Urchins Cap",
        "brand": "Skalop",
        "ability": "Bomb Range Up",
        "rarity": 0
      },
      {
        "id": 1001,
        "key": "CAP001",
        "name": "Lightweight Cap",
        "brand": "Inkline",
        "ability": "Swim Speed Up",
        "rarity": 0
      },
      {
        "id": 1002,
        "key": "CAP002",
        "name": "Takoroka Mesh",
        "brand": "Takoroka",
        "ability": "Defense Up",
        "rarity": 0
      }
    ],
    "clothes": [
      {
        "id": 3001,
        "key": "TLY001",
        "name": "Yellow Layered LS",
        "brand": "SquidForce",
        "ability": "Quick Super Jump",
        "rarity": 0
      },
      {
        "id": 1,
        "key": "First",
        "name": "Basic Tee",
        "brand": "SquidForce",
        "ability": "Quick Respawn",
        "rarity": 0
      },
      {
        "id": 1000,
        "key": "TES000",
        "name": "White Tee",
        "brand": "SquidForce",
        "ability": "Ink Saver (Sub)",
        "rarity": 0
      },
      {
        "id": 1001,
        "key": "TES001",
        "name": "Black Squideye",
        "brand": "Tentatek",
        "ability": "Run Speed Up",
        "rarity": 0
      }
    ],
    "shoes": [
      {
        "id": 1,
        "key": "First",
        "name": "Cream Basics",
        "brand": "Krak-On",
        "ability": "Special Saver",
        "rarity": 0
      },
      {
        "id": 1000,
        "key": "SLO000",
        "name": "Blue Lo-Tops",
        "brand": "Zekko",
        "ability": "Defense Up",
        "rarity": 0
      },
      {
        "id": 1001,
        "key": "SLO001",
        "name": "Banana Basics",
        "brand": "Krak-On",
        "ability": "Bomb Sniffer",
        "rarity": 0
      },
      {
        "id": 1002,
        "key": "SLO002",
        "name": "LE Lo-Tops",
        "brand": "Zekko",
        "ability": "Ink Saver (Sub)",
        "rarity": 2
      }
    ]
  },
  "skinTones": [
    "Tone 1 (lightest)",
    "Tone 2",
    "Tone 3",
    "Tone 4",
    "Tone 5",
    "Tone 6",
    "Tone 7 (darkest)"
  ],
  "eyeColors": [
    "Brown",
    "Pink",
    "Blue",
    "Orange",
    "Green",
    "Black",
    "Yellow"
  ]
};
