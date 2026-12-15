CPP = g++
GCC_TARGET := $(shell gcc -dumpmachine)
MARCH =
ifeq (,$(findstring darwin,$(GCC_TARGET)))
    MARCH += -march=native -fopenmp
endif
CCFLAGS = -Wall -g -std=c++14 -funroll-loops -pthread $(MARCH)
INCLUDES = ./include
INCDIRS = -I$(INCLUDES)
LFLAGS =
DEBUG = 0
LIBS = -lm
BIN = bin
SRC = src
SRCS := $(wildcard $(SRC)/*.cpp)
OBJS := $(patsubst ${SRC}%.cpp,${BIN}%.o,$(SRCS))
DEPS := $(OBJS:.o=.d)
DEPFLAGS = -MMD -MP

MAIN = hanan_router

OPTFLAGS = -O3 -ffast-math
ifeq ($(DEBUG), 1)
OPTFLAGS =
endif

.PHONY: clean

$(MAIN): $(OBJS)
	$(CPP) $(CCFLAGS) $(OPTFLAGS) $(INCDIRS) -o $(MAIN) $(OBJS) $(LFLAGS) $(LIBS)

$(BIN)/%.o: $(SRC)/%.cpp
	@mkdir -p $(dir $@)
	$(CPP) $(CCFLAGS) $(OPTFLAGS) $(INCDIRS) -DDEBUG=$(DEBUG) $(DEPFLAGS) -c $< -o $@

clean:
	rm -rf $(MAIN) $(BIN)/*.o $(BIN)/*.d

-include $(DEPS)
