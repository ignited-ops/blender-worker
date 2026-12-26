import '@testing-library/jest-dom';
import { TextDecoder, TextEncoder } from 'util';

Object.assign(global, { TextDecoder, TextEncoder });

afterEach(() => {
    delete window.__BW_CONFIG__;
    window.history.replaceState(null, '', '/');
});
