declare module '*.module.css' {
    const classes: { readonly [key: string]: string };
    export default classes;
}

declare module '*.css';

declare module '@ctrip/nfes' {
    import * as React from 'react';

    /** NFES 的页面基类。pages/ 下的每个页面都要继承它。 */
    export class BasePage<P = Record<string, unknown>, S = Record<string, unknown>> extends React.Component<P, S> {}
}
