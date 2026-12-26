let exprtsObj = {}


if(process.env["NODEENV"] && process.env["NODEENV"].toLowerCase() === "test"){
    let path = require("path")
    const presets = [
        require.resolve('@ctrip/nfes-next/dist/compiled/babel/preset-typescript'),
        require.resolve('@ctrip/nfes-next/dist/compiled/babel/preset-env'),
        require.resolve('@ctrip/nfes-next/dist/compiled/babel/preset-react'),
        '@ctrip/nfes-next/babel'
    ]
    const plugins = [
        [require.resolve('@ctrip/nfes-next/dist/compiled/babel/plugin-proposal-class-properties')],
        [require.resolve('@babel/plugin-proposal-function-bind')],
        [require.resolve('@babel/plugin-proposal-export-default-from')],
        [
           "babel-plugin-wrap-in-js",
            {
                "extensions": ["css$", "scss$"]
            }
        ],
        [
            "babel-plugin-jsx-svg-inject"
        ]
    ]
    const compact = true
    exprtsObj = {presets, plugins, compact};

}

module.exports = exprtsObj


