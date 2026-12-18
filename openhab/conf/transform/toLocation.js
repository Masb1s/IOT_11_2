(function (input) {
    try {
        var d = JSON.parse(input);
        return d.lat + "," + d.lon;
    } catch (e) {
        return input;
    }
})(input)