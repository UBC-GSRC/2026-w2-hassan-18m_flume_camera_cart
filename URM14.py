class URM14:
    """One ultrasonic distance sensor on the cart's ESP32.

    Offsets are measured from the cart's datum (mm):
        X = along the flume, Y = cross-stream, Z = height above the flume bed.
    """
    def __init__(self, offset_x_mm, offset_y_mm, offset_z_mm, sensor_id):
        self.offset_x_mm = offset_x_mm
        self.offset_y_mm = offset_y_mm
        self.offset_z_mm = offset_z_mm
        self.sensor_id = sensor_id
