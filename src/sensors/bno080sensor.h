/*
	SlimeVR Code is placed under the MIT license
	Copyright (c) 2021 Eiren Rain & SlimeVR contributors

	Permission is hereby granted, free of charge, to any person obtaining a copy
	of this software and associated documentation files (the "Software"), to deal
	in the Software without restriction, including without limitation the rights
	to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
	copies of the Software, and to permit persons to whom the Software is
	furnished to do so, subject to the following conditions:

	The above copyright notice and this permission notice shall be included in
	all copies or substantial portions of the Software.

	THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
	IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
	FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
	AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
	LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
	OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
	THE SOFTWARE.
*/

#ifndef SENSORS_BNO080SENSOR_H
#define SENSORS_BNO080SENSOR_H

#include <BNO080.h>
#include <i2cscan.h>

#include "sensor.h"
#include "sensorinterface/RegisterInterface.h"

#define FLAG_SENSOR_BNO0XX_MAG_ENABLED 1

class BNO080Sensor : public Sensor {
public:
	static constexpr auto TypeID = SensorTypeID::BNO080;
	static constexpr uint8_t Address = 0x4a;

	BNO080Sensor(
		uint8_t id,
		SlimeVR::Sensors::RegisterInterface& registerInterface,
		float rotation,
		SlimeVR::SensorInterface* sensorInterface,
		PinInterface* intPin,
		int
	)
		: Sensor(
			"BNO080Sensor",
			SensorTypeID::BNO080,
			id,
			registerInterface,
			rotation,
			sensorInterface
		)
		, m_IntPin(intPin){};
	~BNO080Sensor(){};
	void motionSetup() override final;
	void postSetup() override { lastData = millis(); }

	void motionLoop() override final;
	void sendData() override final;
	void startCalibration(int calibrationType) override final;
	SensorStatus getSensorState() override final;
	bool isFlagSupported(SensorToggles toggle) const final;
	bool hasNewDataToSend() final;
	void sendTempIfNeeded();

	static SensorTypeID checkPresent(
		SlimeVR::Sensors::RegisterInterface& registerInterface
	) {
		// For BNO, just assume it's there if the sensorOnBus check succeeded
		return SensorTypeID::BNO085;
	}

protected:
	// forwarding constructor
	BNO080Sensor(
		const char* sensorName,
		SensorTypeID imuId,
		uint8_t id,
		SlimeVR::Sensors::RegisterInterface& registerInterface,
		float rotation,
		SlimeVR::SensorInterface* sensorInterface,
		PinInterface* intPin,
		int
	)
		: Sensor(sensorName, imuId, id, registerInterface, rotation, sensorInterface)
		, m_IntPin(intPin){};

private:
	BNO080 imu{};

	PinInterface* m_IntPin;

	uint8_t tap;
	unsigned long lastData = 0;
	uint8_t lastReset = 0;
	BNO080Error lastError{};
	SlimeVR::Configuration::BNO0XXSensorConfig m_Config = {};

	// Magnetometer specific members
	Quat magQuaternion{};
	uint8_t magCalibrationAccuracy = 0;
	float magneticAccuracyEstimate = 999;
	bool newMagData = false;
	bool configured = false;

	// Temperature reading
	float lastReadTemperature = 0;
	uint32_t lastTempPollTime = micros();
	uint32_t m_lastTemperaturePacketSent = 0;

	// Raw magnetometer streaming (RAW_MAGNETOMETER_STREAM)
	static constexpr uint16_t MagReportIntervalMillis = 20;  // 50 Hz
	// 10 Hz at rest, with margin for the jitter of the 20 ms reports
	static constexpr uint32_t MagRestIntervalMicros = 90000;
	int16_t m_lastMagSample[3]{};
	bool m_newMagSample = false;
	uint32_t m_lastMagSampleMicros = 0;
	void readRawMagnetometer();
};

class BNO085Sensor : public BNO080Sensor {
public:
	static constexpr auto TypeID = SensorTypeID::BNO085;
	BNO085Sensor(
		uint8_t id,
		SlimeVR::Sensors::RegisterInterface& registerInterface,
		float rotation,
		SlimeVR::SensorInterface* sensorInterface,
		PinInterface* intPin,
		int extraParam
	)
		: BNO080Sensor(
			"BNO085Sensor",
			SensorTypeID::BNO085,
			id,
			registerInterface,
			rotation,
			sensorInterface,
			intPin,
			extraParam
		){};
};

class BNO086Sensor : public BNO080Sensor {
public:
	static constexpr auto TypeID = SensorTypeID::BNO086;
	BNO086Sensor(
		uint8_t id,
		SlimeVR::Sensors::RegisterInterface& registerInterface,
		float rotation,
		SlimeVR::SensorInterface* sensorInterface,
		PinInterface* intPin,
		int extraParam
	)
		: BNO080Sensor(
			"BNO086Sensor",
			SensorTypeID::BNO086,
			id,
			registerInterface,
			rotation,
			sensorInterface,
			intPin,
			extraParam
		){};
};

#endif
