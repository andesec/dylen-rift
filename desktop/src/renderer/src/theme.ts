import cliffDarkLogo from './assets/logo/cliffside-dark.png';
import cliffLightLogo from './assets/logo/cliffside-light.png';
import focusDarkLogo from './assets/logo/essential-dark.png';
import focusLightLogo from './assets/logo/essential-light.png';
import forestDarkLogo from './assets/logo/forest-dark.png';
import forestLightLogo from './assets/logo/forest-light.png';
import oceanDarkLogo from './assets/logo/ocean-dark.png';
import oceanLightLogo from './assets/logo/ocean-light.png';
import libraryDarkLogo from './assets/logo/library-dark.png';
import libraryLightLogo from './assets/logo/library-light.png';

export interface ThemeDefinition {
  id: string;
  name: string;
  tagline: string;
  darkLogo: string;
  lightLogo: string;
}

export const THEMES: Record<string, ThemeDefinition> = {
  focus: {
    id: 'focus',
    name: 'Essential',
    tagline: 'Distraction-free monochrome for pure clarity.',
    darkLogo: focusDarkLogo,
    lightLogo: focusLightLogo,
  },
  cliff: {
    id: 'cliff',
    name: 'Cliffside Serenity',
    tagline: 'Warm amber & copper tones for focused workflows.',
    darkLogo: cliffDarkLogo,
    lightLogo: cliffLightLogo,
  },
  forest: {
    id: 'forest',
    name: 'Deep Forest',
    tagline: 'Restoring mental energy via organic emerald tones.',
    darkLogo: forestDarkLogo,
    lightLogo: forestLightLogo,
  },
  ocean: {
    id: 'ocean',
    name: 'Oceanic Logic',
    tagline: 'Promoting stability and deep logic processing.',
    darkLogo: oceanDarkLogo,
    lightLogo: oceanLightLogo,
  },
  library: {
    id: 'library',
    name: 'Scholastic Library',
    tagline: 'Dark Academia aesthetic for methodical investigation.',
    darkLogo: libraryDarkLogo,
    lightLogo: libraryLightLogo,
  },
};
