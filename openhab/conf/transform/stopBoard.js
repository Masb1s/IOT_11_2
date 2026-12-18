(function (input) {
    try {
        var d = JSON.parse(input);
        if (d.status === "arrived") {
            return d.vehicle_id + " ПРИБУВ (" + d.stop_name + ")";
        }
        if (d.status === "en_route") {
            return d.vehicle_id + " через " + d.eta_seconds + " с (" + d.distance_m + " м)";
        }
        return "Немає автобусів";
    } catch (e) {
        return input;
    }
})(input)